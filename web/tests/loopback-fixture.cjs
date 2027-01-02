// Embedded servers only need loopback sockets, not subprocess transports.
// On Windows an abrupt Chromium reset can make Proactor shutdown raise before
// the server detaches the socket, leaving wait_closed() blocked at test exit.
const serveLoopback = `
import asyncio
def serve_loopback(server, sock):
    if sys.platform != "win32":
        server.run(sockets=[sock])
        return
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(server.serve(sockets=[sock]))
`;

async function closeFixture(browser, server) {
  try {
    if (browser?.isConnected()) {
      try {
        await Promise.all(browser.contexts().map(context => context.close()));
      } finally {
        await browser.close();
      }
    }
  } finally {
    server.stdin.end();
  }
}

module.exports = { serveLoopback, closeFixture };
