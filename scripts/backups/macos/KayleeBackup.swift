import Foundation

// A dedicated macOS privacy identity for the background backup worker.
// No arbitrary commands or paths are accepted from the caller.
let root = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/HouseholdBackups/iphone-kaylee")
let child = Process()
child.executableURL = URL(fileURLWithPath: "/opt/homebrew/bin/python3")
child.arguments = [root.appendingPathComponent("auto_archive.py").path]
    + (CommandLine.arguments.dropFirst().contains("--status") ? ["--status"] : [])
child.standardOutput = FileHandle.standardOutput
child.standardError = FileHandle.standardError
do {
    try child.run()
    child.waitUntilExit()
    exit(child.terminationStatus)
} catch {
    FileHandle.standardError.write(Data("Kaylee Backup could not start its worker.\n".utf8))
    exit(1)
}
