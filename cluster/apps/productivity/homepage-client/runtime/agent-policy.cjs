// Bound idle outbound connections so Cilium/Linkerd cannot pin an idle widget
// to a retired Pod indefinitely. Active requests and their timeouts are preserved.
const { Agent } = require("node:http");
const installed = Symbol.for("homepage.idle-agent-policy");

if (!Agent.prototype[installed]) {
  const idleTimeout = 5000;
  const activeTimeouts = new WeakMap();
  const keepSocketAlive = Agent.prototype.keepSocketAlive;
  const reuseSocket = Agent.prototype.reuseSocket;

  Agent.prototype.keepSocketAlive = function (socket) {
    const activeTimeout = socket.timeout || 0;
    const keep = keepSocketAlive.call(this, socket);
    if (keep) {
      activeTimeouts.set(socket, activeTimeout);
      socket.setTimeout(Math.min(socket.timeout || idleTimeout, idleTimeout));
    }
    return keep;
  };

  Agent.prototype.reuseSocket = function (socket, request) {
    if (activeTimeouts.has(socket)) {
      socket.setTimeout(activeTimeouts.get(socket));
      activeTimeouts.delete(socket);
    }
    return reuseSocket.call(this, socket, request);
  };

  Object.defineProperty(Agent.prototype, installed, { value: true });
}
