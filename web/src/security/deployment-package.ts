export type WindowsPackageInspection = {
  architecture: "x64" | "arm64" | null;
  message: string;
};

const dosSize = 64;
const signatureAndCoffSize = 24;
const pe64FixedSize = 112;
const sectionSize = 40;
const maxSections = 96;

function unknown(message: string): WindowsPackageInspection {
  return { architecture: null, message };
}

function truncated() {
  return unknown("文件头、节表或声明的数据范围不完整。请核对完整发布包的大小与摘要。");
}

async function headerAt(file: Blob, offset: number, length: number) {
  const bytes = await file.slice(offset, offset + length).arrayBuffer();
  if (bytes.byteLength !== length) throw new RangeError("文件头读取不完整");
  return new DataView(bytes);
}

export async function detectWindowsPackageArchitecture(file: Blob): Promise<WindowsPackageInspection> {
  try {
    if (file.size < dosSize) return truncated();
    const dos = await headerAt(file, 0, dosSize);
    if (dos.getUint16(0, true) !== 0x5a4d) {
      return unknown("此格式无法从 Windows 可执行文件头判定架构。请查阅发布清单。");
    }
    const peOffset = dos.getInt32(0x3c, true);
    if (peOffset < dosSize || peOffset > file.size - signatureAndCoffSize) return truncated();
    const coff = await headerAt(file, peOffset, signatureAndCoffSize);
    if (coff.getUint32(0, true) !== 0x4550) return unknown("缺少有效的 PE 格式标记，请核对包型。");
    const machine = coff.getUint16(4, true);
    const flags = coff.getUint16(22, true);
    if (!(flags & 0x0002) || (flags & (0x2000 | 0x1000))) {
      return unknown("此 PE 文件属于库、系统组件或其他非应用程序，请核对发布包。");
    }
    if (machine !== 0x8664 && machine !== 0xaa64) {
      return unknown("此机器类型超出当前支持的 x64 和 ARM64 格式，请按发布清单确认。");
    }

    // PE32+ fixed optional header, followed by data directories, then the section table.
    const sectionCount = coff.getUint16(6, true);
    const optionalSize = coff.getUint16(20, true);
    const optionalOffset = peOffset + signatureAndCoffSize;
    const sectionsOffset = optionalOffset + optionalSize;
    const sectionsEnd = sectionsOffset + sectionCount * sectionSize;
    if (sectionCount < 1 || sectionCount > maxSections) {
      return unknown("PE 节数超出 Windows 支持范围，请核对文件来源和包型。");
    }
    if (optionalSize < pe64FixedSize || sectionsEnd > file.size) {
      return truncated();
    }
    const optional = await headerAt(file, optionalOffset, pe64FixedSize);
    const subsystem = optional.getUint16(68, true);
    if (optional.getUint16(0, true) !== 0x20b || (subsystem !== 2 && subsystem !== 3)) {
      return unknown("文件头与受支持的 64 位 Windows 桌面或控制台程序格式不符。");
    }
    const headersSize = optional.getUint32(60, true);
    const imageSize = optional.getUint32(56, true);
    const directoryCount = optional.getUint32(108, true);
    if (headersSize < sectionsEnd || headersSize > file.size || imageSize < headersSize || directoryCount * 8 > optionalSize - pe64FixedSize) {
      return truncated();
    }
    // The certificate directory uses a file offset. Only check its extent.
    if (directoryCount > 4) {
      const cert = await headerAt(file, optionalOffset + pe64FixedSize + 4 * 8, 8);
      const start = cert.getUint32(0, true);
      const length = cert.getUint32(4, true);
      if ((start === 0) !== (length === 0) || (length && (start < headersSize || start + length > file.size))) {
        return truncated();
      }
    }
    const entryPoint = optional.getUint32(16, true);
    const sections = await headerAt(file, sectionsOffset, sectionCount * sectionSize);
    let hasExecutableEntry = false;
    for (let i = 0; i < sections.byteLength; i += sectionSize) {
      const rva = sections.getUint32(i + 12, true);
      const virtualSize = sections.getUint32(i + 8, true);
      const rawSize = sections.getUint32(i + 16, true);
      const rawStart = sections.getUint32(i + 20, true);
      if (rva + virtualSize > imageSize) return truncated();
      if (rawSize && (rawStart < headersSize || rawStart + rawSize > file.size)) return truncated();
      const backedSize = Math.min(rawSize, virtualSize || rawSize);
      if ((sections.getUint32(i + 36, true) & 0x20000000) && entryPoint > 0 && entryPoint < imageSize && entryPoint >= rva && entryPoint - rva < backedSize) {
        hasExecutableEntry = true;
      }
    }
    if (!hasExecutableEntry) return unknown("未找到可核对的应用程序入口，请按发布清单确认架构。");
    const architecture = machine === 0x8664 ? "x64" : "arm64";
    return {
      architecture,
      message: `本地文件头标记的启动程序架构为 ${architecture}。请对照发布清单确认安装目标架构。`,
    };
  } catch {
    return unknown("本地文件读取失败，请重新选择文件或按发布清单确认架构。");
  }
}
