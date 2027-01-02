# Third-party software

[Project](README.md) · [简体中文](THIRD_PARTY.zh-CN.md)

Hive distributes its original contributions under [Apache-2.0](LICENSE). Third-party code, fonts and dependencies retain their own licenses.

| Component | Distribution | Versions and notices |
| --- | --- | --- |
| Alveary console and workspace dependencies | Source packages include npm lockfiles. The prebuilt package also contains browser assets. | [Frontend licenses](licenses/frontend.txt) · [Console lockfile](console/package-lock.json) · [Workspace lockfile](web/package-lock.json) |
| IBM Plex Mono and Space Grotesk | Local fonts bundled by the console build | [IBM Plex Mono](console/public/licenses/OFL-IBMPlexMono.txt) · [Space Grotesk](console/public/licenses/OFL-SpaceGrotesk.txt) |
| [swarm-mvp](https://github.com/macong0420/swarm-mvp) | Optional parallel coding engine pinned to `633eab4696cc977f7a489350544a006a4a725395`, with local adapters and 17 documented file patches | [MIT license](integrations/swarm/LICENSE) · [Upstream hashes](integrations/swarm/upstream.json) · [Patch records](integrations/swarm/upstream-patches.json) |
| Assistant desktop | Local integration files only. Building the optional image installs third-party programs. | [Component notices](integrations/assistant-desktop/THIRD_PARTY_NOTICES.md) |
| Search adapters | Includes adapter code, configuration and version records. Supply the external services, images, browser and keys separately. | [Components](integrations/search/versions.json) · [Setup](docs/local-search-stack.md) |
| Python runtime and test dependencies | Install from [pyproject.toml](pyproject.toml) and [uv.lock](uv.lock). The archives omit the interpreter and virtual environment. | Refer to each package's license and metadata. |

The project license does not grant additional rights to third-party services, models, upstream projects or trademarks. Preserve applicable notices when integrating, hosting or redistributing these components.
