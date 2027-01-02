# 第三方组件与来源

[English](THIRD_PARTY.md) · [项目首页](README.zh-CN.md)

Apache-2.0 覆盖本发行包中由 Hive 项目提供并按该许可证授权的原创代码。第三方代码、字体和依赖保留各自的许可。

| 组件 | 发布内容 | 原始声明与版本 |
| --- | --- | --- |
| Alveary 控制台和工作空间的前端依赖 | 源码包提供 npm 锁文件，含界面包另带构建产物 | [依赖的原始许可文本](licenses/frontend.txt)、[控制台锁文件](console/package-lock.json)、[工作空间锁文件](web/package-lock.json) |
| IBM Plex Mono、Space Grotesk | 本地字体由前端构建引入 | [IBM Plex Mono](console/public/licenses/OFL-IBMPlexMono.txt) · [Space Grotesk](console/public/licenses/OFL-SpaceGrotesk.txt) |
| [swarm-mvp](https://github.com/macong0420/swarm-mvp) | 可选的并行编码引擎。固定版本 `633eab4696cc977f7a489350544a006a4a725395`，保留上游源码、17 份文件补丁记录和本地适配器 | [MIT 许可证](integrations/swarm/LICENSE) · [原文件摘要](integrations/swarm/upstream.json) · [修改记录](integrations/swarm/upstream-patches.json) |
| 助理桌面 | 仅含本地集成文件，可选镜像构建时会安装第三方软件。 | [组件声明](integrations/assistant-desktop/THIRD_PARTY_NOTICES.md) |
| 检索适配器 | 只提供适配代码、配置和外部版本记录。第三方服务源仓库、容器镜像、浏览器和密钥均需自行准备 | [检索组件清单](integrations/search/versions.json) · [接入说明](docs/local-search-stack.zh-CN.md) |
| Python 运行时与测试依赖 | 使用 [pyproject.toml](pyproject.toml) 与 [uv.lock](uv.lock) 安装，压缩包未附带解释器和虚拟环境 | 以各安装包内的 LICENSE 和元数据为准 |

第三方扩展的网络服务、模型接口、上游项目及其商标不因本项目采用 Apache-2.0 而获得新的授权。集成、托管或再分发其他组件时，请保留相应声明并按原许可处理。
