// Run before Kuma starts: retain the existing shared administrator and delegate
// its browser login to the Authentik-protected, isolated ingress listener.
const fs = require("node:fs");
const { spawn } = require("node:child_process");
const { setTimeout: delay } = require("node:timers/promises");

async function configure(connection) {
    await connection.beginTransaction();
    try {
        const [users] = await connection.execute("SELECT id,username,active FROM user ORDER BY id FOR UPDATE");
        if (users.length !== 1 || users[0].id !== 1 || users[0].username !== "rcrumana" || users[0].active !== 1) {
            throw new Error("Refusing to change login for an unexpected Kuma administrator");
        }
        await connection.execute(
            "INSERT INTO setting (`key`,value,`type`) VALUES (?,?,?) ON DUPLICATE KEY UPDATE value=VALUES(value),`type`=VALUES(`type`)",
            ["disableAuth", "true", "general"],
        );
        await connection.commit();
    } catch (error) {
        await connection.rollback();
        throw error;
    }
}

async function main() {
    const configPath = "/app/data/db-config.json";
    if (!fs.existsSync(configPath)) {
        console.log("Fresh Kuma installation: native administrator setup is still required.");
        return;
    }
    if (JSON.parse(fs.readFileSync(configPath)).type !== "embedded-mariadb") {
        throw new Error("Review Kuma's authentication initialization for the new database backend");
    }
    if (!fs.existsSync("/app/data/mariadb")) {
        console.log("Fresh Kuma database: native administrator setup is still required.");
        return;
    }
    const mysql = require("/app/node_modules/mysql2/promise");
    fs.mkdirSync("/app/data/run", { recursive: true });
    // Use a private socket and no TCP listener. The application helper leaves
    // an extra client open, so use the same server binary directly for this
    // bounded, offline metadata transaction.
    const child = spawn("mariadbd", [
        "--user=node", "--datadir=/app/data/mariadb",
        "--socket=/app/data/run/mariadb.sock", "--pid-file=/app/data/run/mysqld.pid",
        "--skip-networking",
    ], { stdio: "ignore" });
    let closed = false;
    let exitCode;
    let spawnError;
    child.on("error", error => { spawnError = error; });
    const stopped = new Promise(resolve => child.once("close", code => {
        closed = true;
        exitCode = code;
        resolve();
    }));
    let connection;
    try {
        for (let attempt = 0; attempt < 60; attempt++) {
            if (closed || spawnError) throw new Error("Embedded database exited during startup");
            try {
                connection = await mysql.createConnection({
                    socketPath: "/app/data/run/mariadb.sock",
                    user: require("node:os").userInfo().username,
                    database: "kuma",
                });
                break;
            } catch {
                await delay(500);
            }
        }
        if (!connection) throw new Error("Embedded database startup timed out");
        await configure(connection);
        console.log("Kuma delegates browser login to Authentik; existing administrator and monitors are preserved.");
    } finally {
        if (connection) await connection.end();
        if (!closed) child.kill("SIGTERM");
        let timeout;
        try {
            await Promise.race([stopped, new Promise((_, reject) => {
                timeout = setTimeout(() => reject(new Error("Database shutdown timed out")), 30000);
            })]);
        } finally {
            clearTimeout(timeout);
        }
        if (exitCode !== 0) throw new Error("Embedded database did not stop cleanly");
    }
}

module.exports = { configure };
if (require.main === module) {
    main().catch(() => {
        console.error("Kuma browser authentication initialization failed; application startup is blocked.");
        process.exitCode = 1;
    });
}
