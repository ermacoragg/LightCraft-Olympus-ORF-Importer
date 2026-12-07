import AppKit
import CoreServices

private final class SourceWatcher {
    private let workspace = NSWorkspace.shared
    private let work = DispatchQueue(label: "LightCraft sources")
    private let python: URL
    private let handler: String
    private let settings: WatcherSettings?
    private let statePath: String?
    private var observed: [String: UUID] = [:]
    private var folderDelay: DispatchWorkItem?
    private var folderActive = false
    private var folderDirty = false
    private var fileEvents: FSEventStreamRef?
    private var observers: [NSObjectProtocol] = []

    init(python: String, handler: String, settings: WatcherSettings?, statePath: String?) {
        self.python = URL(fileURLWithPath: python)
        self.handler = handler
        self.settings = settings
        self.statePath = statePath
    }

    private func mountPath(_ note: Notification) -> String? {
        guard let url = note.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL else { return nil }
        let path = url.standardizedFileURL
        return path.deletingLastPathComponent().path == "/Volumes" ? path.path : nil
    }

    func run() {
        let center = workspace.notificationCenter
        observers.append(center.addObserver(forName: NSWorkspace.didMountNotification,
                                             object: workspace, queue: .main) { [weak self] note in
            self?.didMount(note)
        })
        observers.append(center.addObserver(forName: NSWorkspace.didUnmountNotification,
                                             object: workspace, queue: .main) { [weak self] note in
            guard let self else { return }
            if let path = self.mountPath(note) ?? note.userInfo?["NSDevicePath"] as? String {
                self.observed.removeValue(forKey: path)
            }
        })
        if let settings, statePath != nil {
            startFolderWatch(settings.watchedFolder)
        }
        print("LightCraft · monitor sorgenti pronto")
        fflush(stdout)
        RunLoop.main.run()
    }

    private func didMount(_ note: Notification) {
        guard let path = mountPath(note), observed[path] == nil,
              settings?.mountPoint == nil || settings?.mountPoint == path else { return }
        let generation = UUID()
        observed[path] = generation
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
            guard let self, self.observed[path] == generation else { return }
            let url = URL(fileURLWithPath: path, isDirectory: true)
            guard let flags = try? url.resourceValues(forKeys: [.volumeIsLocalKey, .volumeIsInternalKey,
                                                                .volumeIsEjectableKey, .volumeIsRemovableKey]),
                  flags.volumeIsLocal == true,
                  flags.volumeIsInternal == false || flags.volumeIsEjectable == true || flags.volumeIsRemovable == true else {
                self.observed.removeValue(forKey: path)
                return
            }
            var info = stat()
            guard lstat(path, &info) == 0 else {
                self.observed.removeValue(forKey: path)
                return
            }
            print("Volume montato: \(path)")
            fflush(stdout)
            self.launch([path, String(info.st_dev)])
        }
    }

    private func startFolderWatch(_ folder: String) {
        var context = FSEventStreamContext(version: 0, info: Unmanaged.passUnretained(self).toOpaque(),
                                           retain: nil, release: nil, copyDescription: nil)
        let callback: FSEventStreamCallback = { _, info, _, _, _, _ in
            guard let info else { return }
            Unmanaged<SourceWatcher>.fromOpaque(info).takeUnretainedValue().folderChanged()
        }
        let flags = FSEventStreamCreateFlags(kFSEventStreamCreateFlagFileEvents | kFSEventStreamCreateFlagWatchRoot)
        guard let stream = FSEventStreamCreate(nil, callback, &context, [folder] as CFArray,
                                               FSEventStreamEventId(kFSEventStreamEventIdSinceNow), 1.0, flags) else {
            report("Impossibile monitorare \(folder)")
            return
        }
        FSEventStreamSetDispatchQueue(stream, .main)
        guard FSEventStreamStart(stream) else {
            FSEventStreamInvalidate(stream)
            FSEventStreamRelease(stream)
            report("Impossibile monitorare \(folder)")
            return
        }
        fileEvents = stream
        print("Cartella monitorata: \(folder)")
        fflush(stdout)
        folderChanged()
    }

    private func folderChanged() {
        guard let folder = settings?.watchedFolder, let statePath else { return }
        folderDirty = true
        if folderActive { return }
        folderDelay?.cancel()
        let next = DispatchWorkItem { [weak self] in
            guard let self, self.folderDirty, !self.folderActive else { return }
            self.folderActive = true
            self.folderDirty = false
            self.launch(["--watch-folder", folder, statePath]) { [weak self] in
                guard let self else { return }
                self.folderActive = false
                if self.folderDirty { self.folderChanged() }
            }
        }
        folderDelay = next
        // Let normal Finder copies settle before building the preview.
        DispatchQueue.main.asyncAfter(deadline: .now() + 6, execute: next)
    }

    private func launch(_ arguments: [String], completion: (() -> Void)? = nil) {
        work.async { [python, handler] in
            defer {
                if let completion { DispatchQueue.main.async { completion() } }
            }
            let process = Process()
            process.executableURL = python
            process.arguments = ["-u", handler] + arguments
            do {
                try process.run()
                process.waitUntilExit()
            } catch {
                Self.report("Impossibile aprire l’importer: \(error)")
            }
        }
    }

    private static func report(_ message: String) {
        FileHandle.standardError.write(Data("LightCraft · \(message)\n".utf8))
    }

    private func report(_ message: String) {
        Self.report(message)
    }
}

@main
private struct WatcherApp {
    static func main() throws {
        let args = CommandLine.arguments
        guard args.count == 3 || args.count == 5 else { exit(64) }
        let settings = try args.count == 5
            ? JSONDecoder().decode(WatcherSettings.self, from: Data(contentsOf: URL(fileURLWithPath: args[3])))
            : nil
        let watcher = SourceWatcher(python: args[1], handler: args[2], settings: settings,
                                    statePath: args.count == 5 ? args[4] : nil)
        watcher.run()
    }
}
