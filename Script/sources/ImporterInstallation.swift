import Foundation
import CryptoKit

struct InstallerError: LocalizedError {
    let errorDescription: String?
    init(_ message: String) { errorDescription = message }
}

struct CommandResult {
    let status: Int32
    let output: Data
    var text: String { String(decoding: output, as: UTF8.self) }
}

@discardableResult
func runCommand(_ executable: String, _ arguments: [String]) throws -> CommandResult {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: executable)
    process.arguments = arguments
    let output = Pipe()
    process.standardOutput = output
    process.standardError = output
    try process.run()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    return CommandResult(status: process.terminationStatus, output: data)
}

struct RuntimePayload {
    static let binaries = ["LightCraft Import Progress", "LightCraft SD Watcher"]
    let directory: URL
    let version: String

    var pythonRuntime: URL { directory.appendingPathComponent("LightCraft Importer.pyz") }

    var contents: [String] {
        let optionalLicense = FileManager.default.fileExists(atPath: directory.appendingPathComponent("LICENSE").path)
        return ["LightCraft Importer.pyz", "Localizations.json", "BuildInfo.json"] + Self.binaries
            + (optionalLicense ? ["LICENSE"] : [])
    }

    func releaseName() throws -> String {
        var digest = SHA256()
        for name in contents {
            digest.update(data: try Data(contentsOf: directory.appendingPathComponent(name)))
        }
        let hash = digest.finalize().prefix(6).map { String(format: "%02x", $0) }.joined()
        return "\(version)-\(hash)"
    }

    func install(under storage: URL) throws -> URL {
        let fm = FileManager.default
        let versions = storage.appendingPathComponent("Versions", isDirectory: true)
        try fm.createDirectory(at: versions, withIntermediateDirectories: true)
        let destination = versions.appendingPathComponent(try releaseName(), isDirectory: true)
        if fm.fileExists(atPath: destination.path) {
            for name in contents {
                let current = destination.appendingPathComponent(name)
                let bundled = directory.appendingPathComponent(name)
                guard fm.contentsEqual(atPath: current.path, andPath: bundled.path),
                      !Self.binaries.contains(name) || fm.isExecutableFile(atPath: current.path) else {
                    throw InstallerError(L("Una copia installata del runtime risulta modificata: %@", destination.path))
                }
            }
            return destination
        }

        let staging = versions.appendingPathComponent(".stage-\(UUID().uuidString)", isDirectory: true)
        try fm.createDirectory(at: staging, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: staging) }
        for name in contents {
            let from = directory.appendingPathComponent(name)
            let to = staging.appendingPathComponent(name)
            try fm.copyItem(at: from, to: to)
            guard fm.contentsEqual(atPath: from.path, andPath: to.path),
                  !Self.binaries.contains(name) || fm.isExecutableFile(atPath: to.path) else {
                throw InstallerError(L("Copia del runtime incompleta: %@", name))
            }
        }
        try fm.moveItem(at: staging, to: destination)
        return destination
    }
}

struct ImporterInstallation {
    let project: URL
    let storage: URL
    let agentDirectory: URL
    let label: String
    let domain: String
    let payload: RuntimePayload

    var configuration: URL { storage.appendingPathComponent("sources.json") }
    var plist: URL { agentDirectory.appendingPathComponent(label + ".plist") }
    var service: String { domain + "/" + label }
    var logs: URL { project.appendingPathComponent("Logs", isDirectory: true) }

    var settings: WatcherSettings? {
        guard let data = try? Data(contentsOf: configuration) else { return nil }
        return try? JSONDecoder().decode(WatcherSettings.self, from: data)
    }

    var isLoaded: Bool {
        (try? runCommand("/bin/launchctl", ["print", service]).status) == 0
    }

    func currentVersion() -> Bool {
        guard let bytes = try? Data(contentsOf: plist),
              let object = try? PropertyListSerialization.propertyList(from: bytes, format: nil),
              let spec = object as? [String: Any],
              let arguments = spec["ProgramArguments"] as? [String],
              let release = try? payload.releaseName() else { return false }
        let expected = storage.appendingPathComponent("Versions/\(release)/LightCraft SD Watcher").path
        return arguments.first == expected && isLoaded && settings != nil
    }

    func normalizeWatchedFolder(_ value: URL) throws -> URL {
        let folder = value.resolvingSymlinksInPath().standardizedFileURL
        let project = project.resolvingSymlinksInPath().standardizedFileURL
        let internalNames = ["ORF", "IMPORTED", "DNG", "Logs", "Jobs", "Script", "SD Inbox", "Folder Inbox"]
        let excluded = internalNames.map { project.appendingPathComponent($0).path }
            + [storage.resolvingSymlinksInPath().standardizedFileURL.path]
        guard folder.path != "/", !excluded.contains(where: {
            folder.path == $0 || folder.path.hasPrefix($0 + "/") || $0.hasPrefix(folder.path + "/")
        }) else {
            throw InstallerError(L("Scegli una cartella separata da ORF, archivio e cartelle di lavoro dell’importer."))
        }
        guard try folder.resourceValues(forKeys: [.isDirectoryKey]).isDirectory == true else {
            throw InstallerError(L("La cartella da monitorare deve esistere."))
        }
        return folder
    }

    func install(_ settings: WatcherSettings, python: String) throws {
        let watched = try normalizeWatchedFolder(URL(fileURLWithPath: settings.watchedFolder))
        if let point = settings.mountPoint,
           URL(fileURLWithPath: point).standardizedFileURL.deletingLastPathComponent().path != "/Volumes" {
            throw InstallerError(L("Il punto di mount deve essere un volume sotto /Volumes."))
        }
        let fm = FileManager.default
        try fm.createDirectory(at: logs, withIntermediateDirectories: true)
        try fm.createDirectory(at: agentDirectory, withIntermediateDirectories: true)
        try fm.createDirectory(at: storage, withIntermediateDirectories: true)
        let lock = open(logs.appendingPathComponent(".importer-v5.lock").path,
                        O_RDWR | O_CREAT | O_NOFOLLOW, mode_t(0o600))
        guard lock >= 0 else { throw InstallerError(L("Impossibile aprire il lock di LightCraft Importer.")) }
        defer { close(lock) }
        guard flock(lock, LOCK_EX | LOCK_NB) == 0 else {
            throw InstallerError(L("Un’importazione in corso sta usando LightCraft. Riprova al termine."))
        }

        let directory = try payload.install(under: storage)
        let logPath = logs.appendingPathComponent("source-watcher.log").path
        let spec: [String: Any] = [
            "Label": label,
            "ProgramArguments": [directory.appendingPathComponent("LightCraft SD Watcher").path,
                                 python, directory.appendingPathComponent("LightCraft Importer.pyz").path,
                                 configuration.path, storage.appendingPathComponent("folder-state.json").path],
            "WorkingDirectory": project.path,
            "LimitLoadToSessionType": "Aqua", "RunAtLoad": true, "KeepAlive": true, "ThrottleInterval": 10,
            "EnvironmentVariables": ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                     "LIGHTCRAFT_PROJECT_ROOT": project.path],
            "StandardOutPath": logPath, "StandardErrorPath": logPath,
        ]
        let allSettings = WatcherSettings(watchedFolder: watched.path, mountPoint: settings.mountPoint)
        let configData = try JSONEncoder().encode(allSettings)
        let plistData = try PropertyListSerialization.data(fromPropertyList: spec, format: .xml, options: 0)
        let previousPlist = try formerContents(plist)
        let previousConfig = try formerContents(configuration)
        let previouslyLoaded = isLoaded

        if previouslyLoaded {
            let result = try runCommand("/bin/launchctl", ["bootout", service])
            guard result.status == 0 else { throw InstallerError(result.text) }
        }

        do {
            try configData.write(to: configuration, options: .atomic)
            try plistData.write(to: plist, options: .atomic)
            let result = try runCommand("/bin/launchctl", ["bootstrap", domain, plist.path])
            guard result.status == 0 else { throw InstallerError(result.text) }
            for _ in 0..<20 {
                let status = try runCommand("/bin/launchctl", ["print", service])
                if status.status == 0 && status.text.contains("state = running") {
                    return
                }
                Thread.sleep(forTimeInterval: 0.25)
            }
            throw InstallerError(L("Il watcher è stato registrato ma macOS non lo ha avviato. Consulta %@.", logPath))
        } catch {
            if isLoaded { _ = try? runCommand("/bin/launchctl", ["bootout", service]) }
            do {
                try restoreContents(previousConfig, at: configuration)
                try restoreContents(previousPlist, at: plist)
                if previouslyLoaded && previousPlist != nil {
                    let result = try runCommand("/bin/launchctl", ["bootstrap", domain, plist.path])
                    if result.status != 0 { throw InstallerError(result.text) }
                }
            } catch let rollback {
                throw InstallerError(L("Installazione non riuscita. Ripristino incompleto: %@", rollback.localizedDescription))
            }
            throw error
        }
    }

    private func formerContents(_ url: URL) throws -> Data? {
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        return try Data(contentsOf: url)
    }

    private func restoreContents(_ data: Data?, at url: URL) throws {
        if let data {
            try data.write(to: url, options: .atomic)
        } else if FileManager.default.fileExists(atPath: url.path) {
            try FileManager.default.removeItem(at: url)
        }
    }
}

func pythonInterpreter() -> String? {
    let directories = ["/opt/homebrew/bin", "/usr/local/bin", "/Library/Frameworks/Python.framework/Versions/Current/bin"]
    for directory in directories {
        let executable = directory + "/python3"
        if FileManager.default.isExecutableFile(atPath: executable),
           let result = try? runCommand(executable, ["-c", "import sys; sys.exit(sys.version_info < (3, 10))"]),
           result.status == 0 {
            return executable
        }
    }
    return nil
}
