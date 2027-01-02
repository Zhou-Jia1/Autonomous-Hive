# Independent desktop third-party components

Verified against upstream primary license documents and installed Debian package copyright records on 2026-11-29. This integration contains independently authored glue. No RokBot source, binaries, official container, UI package, logos or assets are included.

| Component | Version in local acceptance image | License/source record |
| --- | --- | --- |
| noVNC | Debian `1:1.3.0-1` | Core JavaScript MPL-2.0; vendored portions retain their own notices. [Upstream version license](https://github.com/novnc/noVNC/blob/v1.3.0/LICENSE.txt) |
| Chromium | `156.0.8078.114-1~deb12u1` | Chromium BSD-style license plus individual third-party notices. [Upstream license](https://chromium.googlesource.com/chromium/src/+/main/LICENSE) |
| X.Org/Xvfb | `2:21.1.7-3+deb12u13` | X.Org components include MIT/X11 and other component licenses. [X.Org license guide](https://www.x.org/releases/current/doc/xorg-docs/License.html) |
| x11vnc | `0.9.16-9` | Debian record identifies GPL-2.0 and component notices. [Upstream COPYING](https://github.com/LibVNC/x11vnc/blob/master/COPYING) |
| Openbox | `3.6.1-10` | Installed `/usr/share/doc/openbox/copyright` identifies GPL-2+ and other portions. [Debian source package](https://sources.debian.org/src/openbox/3.6.1-10/) |
| xterm | `379-1` | Retains `/usr/share/doc/xterm/copyright` and its MIT-style and component notices. [Upstream license](https://invisible-island.net/xterm/xterm.faq.html#license) |
| xdotool | `1:3.20160805.1-5` | Retains Debian and upstream notices. [Upstream copyright](https://github.com/jordansissel/xdotool/blob/master/COPYRIGHT) |
| scrot | `1.8.1-1` | Retains Debian and upstream notices. [Upstream license](https://github.com/resurrecting-open-source-projects/scrot/blob/master/COPYING) |
| Python/websocket-client | Debian Python 3 / `1.2.3-1` | Python PSF license and websocket-client Apache-2.0. [Python license](https://docs.python.org/3/license.html), [websocket-client license](https://github.com/websocket-client/websocket-client/blob/master/LICENSE) |
| Noto CJK fonts | Debian `1:20220127+repack1-1` | SIL Open Font License; installed copyright notice retained. [Upstream license](https://github.com/notofonts/noto-cjk/blob/main/Sans/LICENSE) |

The image retains Debian package copyright files in `/usr/share/doc/*/copyright` and common license texts in `/usr/share/common-licenses`. Transitive distribution packages retain their own terms; the table is an inventory of directly selected runtime components, not a replacement for those records. Fonts, libraries and any distribution-provided websockify packages are not relicensed by this integration. The backend implements its own bounded WebSocket/TCP bridge and does not start a separate websockify server.

Before redistributing a built image, retain all notices and satisfy the source distribution requirements for the GPL/LGPL/MPL components and other package-specific requirements. Obtain matching source packages from the configured Debian archive, including applicable Debian patches, and keep the built image's package manifest and source correspondence with the release. Do not describe the whole image as permissively licensed or as containing only MIT/BSD software.

Operational configuration follows [Docker's resource constraint documentation](https://docs.docker.com/engine/containers/resource_constraints/) and [port publishing documentation](https://docs.docker.com/engine/network/port-publishing/). Bindings are explicitly localhost-only; the trusted Docker host is part of this implementation's security boundary.
