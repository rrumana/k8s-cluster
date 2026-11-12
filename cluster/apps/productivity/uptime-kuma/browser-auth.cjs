// Run before Kuma starts: retain the existing shared administrator and delegate
// its browser login to the Authentik-protected, isolated ingress listener.
const fs = require("node:fs");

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
    const { EmbeddedMariaDB } = require("/app/server/embedded-mariadb");
    const mysql = require("/app/node_modules/mysql2/promise");
    const embedded = EmbeddedMariaDB.getInstance();
    let connection;
    try {
        await embedded.start();
        connection = await mysql.createConnection({
            socketPath: embedded.socketPath,
            user: embedded.username,
            database: "kuma",
        });
        await configure(connection);
        console.log("Kuma delegates browser login to Authentik; existing administrator and monitors are preserved.");
    } finally {
        if (connection) await connection.end();
        const child = embedded.childProcess;
        if (child) {
            const stopped = new Promise(resolve => child.once("close", resolve));
            // MariaDB ignores SIGINT in this image; SIGTERM flushes and closes
            // it cleanly before the application's database process can start.
            child.kill("SIGTERM");
            let timeout;
            try {
                await Promise.race([stopped, new Promise((_, reject) => {
                    timeout = setTimeout(() => reject(new Error("Database shutdown timed out")), 30000);
                })]);
            } finally {
                clearTimeout(timeout);
            }
        }
    }
}

module.exports = { configure };
if (require.main === module) {
    main().catch(() => {
        console.error("Kuma browser authentication initialization failed; application startup is blocked.");
        process.exitCode = 1;
    });
}
