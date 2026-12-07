import AppKit

private struct MountedCard: Decodable {
    let path: String
    let name: String
    let device: Int
}

private final class ImporterLauncher: NSObject, NSApplicationDelegate {
    let installation: ImporterInstallation
    init(installation: ImporterInstallation) {
        self.installation = installation
    }

    private let appMenu = ImporterAppMenu()
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 545, height: 360),
                                  styleMask: [.titled, .closable, .miniaturizable],
                                  backing: .buffered, defer: false)

    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = "LightCraft Importer"
        window.isReleasedWhenClosed = false
        appMenu.didChangeLanguage = { [weak self] in self?.buildWindow() }
        appMenu.install()
        buildWindow()
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if ImporterLocalization.savedLanguage == nil {
            DispatchQueue.main.async { self.chooseLanguage() }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    private func buildWindow() {
        let icon = NSImageView(image: ImporterIcon.image())
        icon.widthAnchor.constraint(equalToConstant: 64).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 64).isActive = true
        let title = NSTextField(labelWithString: "LightCraft Importer")
        title.font = .systemFont(ofSize: 24, weight: .semibold)
        let heading = NSStackView(views: [icon, title])
        heading.spacing = 12
        heading.alignment = .centerY

        let prompt = NSTextField(wrappingLabelWithString: L("La dashboard mostrerà le anteprime e potrai scegliere le foto da importare."))
        prompt.textColor = .secondaryLabelColor
        let status = NSTextField(wrappingLabelWithString: installation.currentVersion()
                                 ? L("Watcher attivo")
                                 : L("Configura il watcher per monitorare una cartella e le schede SD."))
        status.textColor = .secondaryLabelColor
        let card = button(L("Scheda SD"), #selector(openCard))
        let folder = button(L("Scegli una cartella"), #selector(openFolder))
        card.keyEquivalent = "\r"
        let inputs = NSStackView(views: [card, folder])
        inputs.spacing = 10

        let watcher = button(installation.currentVersion() ? L("Configura il watcher") : L("Configura e installa"),
                             #selector(configureWatcher))
        let language = button(L("Lingua…"), #selector(chooseLanguage))
        let settings = NSStackView(views: [watcher, language])
        settings.spacing = 10
        let stack = NSStackView(views: [heading, prompt, inputs, status, settings])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 15
        stack.setCustomSpacing(24, after: inputs)
        stack.translatesAutoresizingMaskIntoConstraints = false
        let view = NSView()
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 26),
            stack.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -26),
            stack.centerYAnchor.constraint(equalTo: view.centerYAnchor),
        ])
        window.contentView = view
    }

    private func button(_ title: String, _ action: Selector) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.bezelStyle = .rounded
        return button
    }

    @objc private func chooseLanguage() {
        let alert = makeAlert(L("Lingua dell’interfaccia"), L("Scegli la lingua di LightCraft Importer."))
        let popup = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 255, height: 26))
        let languages = ImporterLanguage.allCases
        popup.addItems(withTitles: languages.map(\.name))
        popup.selectItem(at: languages.firstIndex(of: ImporterLocalization.language) ?? 0)
        alert.accessoryView = popup
        alert.addButton(withTitle: L("Continua"))
        alert.addButton(withTitle: L("Annulla")).keyEquivalent = "\u{1b}"
        alert.beginSheetModal(for: window) { response in
            if response == .alertFirstButtonReturn && languages.indices.contains(popup.indexOfSelectedItem) {
                self.appMenu.selectLanguage(languages[popup.indexOfSelectedItem])
            }
        }
    }

    private func checkedPython() -> String? {
        ImporterPrerequisites.checkBeforeSetup()
    }

    @objc private func configureWatcher() {
        if let python = checkedPython(), configure(python: python) { buildWindow() }
    }

    private func configure(python: String) -> Bool {
        let current = installation.settings
        guard let selected = chooseDirectory(title: L("Scegli la cartella da monitorare"),
                                             hint: L("Scegli la cartella in cui vuoi depositare gli ORF da esaminare."),
                                             initial: current.map { URL(fileURLWithPath: $0.watchedFolder) }) else {
            return false
        }
        do {
            let watched = try installation.normalizeWatchedFolder(selected)
            let alert = makeAlert(L("Punto di mount della scheda SD"),
                                  L("Indica il percorso sotto /Volumes o abilita il rilevamento di qualsiasi scheda SD. Puoi indicare il nome della scheda anche quando è scollegata."))
            let detected = (try? mountedCards(python: python, mount: nil)) ?? []
            let field = NSTextField(string: current?.mountPoint ?? detected.first?.path ?? "/Volumes/")
            field.frame.size.width = 300
            field.placeholderString = "/Volumes/OM SYSTEM"
            field.setAccessibilityLabel(L("Percorso di montaggio della scheda SD"))
            alert.accessoryView = field
            alert.window.initialFirstResponder = field
            alert.addButton(withTitle: L("Usa questo punto di mount"))
            alert.addButton(withTitle: L("Qualsiasi scheda SD")).keyEquivalent = ""
            alert.addButton(withTitle: L("Annulla")).keyEquivalent = "\u{1b}"
            let response = alert.runModal()
            guard response == .alertFirstButtonReturn || response == .alertSecondButtonReturn else { return false }
            let point = response == .alertFirstButtonReturn
                ? URL(fileURLWithPath: field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines))
                    .standardizedFileURL.path
                : nil
            try installation.install(WatcherSettings(watchedFolder: watched.path, mountPoint: point), python: python)
            return true
        } catch {
            message(L("Configurazione non riuscita"), error.localizedDescription)
            return false
        }
    }

    @objc private func openCard() {
        guard let python = checkedPython() else { return }
        let settings = installation.settings
        do {
            let cards = try mountedCards(python: python, mount: settings?.mountPoint)
            if cards.isEmpty {
                let hint = settings == nil
                    ? L("Inserisci la scheda, poi scegli di nuovo Scheda SD, oppure configura il watcher.")
                    : (settings?.mountPoint.map { L("Punto di mount configurato: %@.", $0) }
                       ?? L("Il watcher rileverà la scheda appena sarà montata."))
                message(L("Inserisci la scheda SD"), hint)
            } else if let card = chooseCard(cards) {
                try start(python: python, arguments: ["--sd", card.path, String(card.device)])
            }
        } catch {
            message(L("Scheda SD non disponibile"), error.localizedDescription)
        }
    }

    @objc private func openFolder() {
        guard let python = checkedPython(),
              let folder = chooseDirectory(title: L("Scegli la cartella da esaminare"),
                                           hint: L("Verranno cercati gli ORF anche nelle sottocartelle."),
                                           initial: installation.settings.map { URL(fileURLWithPath: $0.watchedFolder) })
        else { return }
        do {
            try start(python: python, arguments: ["--folder", folder.path])
        } catch {
            message(L("Impossibile aprire la dashboard"), error.localizedDescription)
        }
    }

    private func chooseCard(_ cards: [MountedCard]) -> MountedCard? {
        if cards.count == 1 { return cards.first }
        let alert = makeAlert(L("Scegli la scheda SD"), L("Sono montate più schede compatibili."))
        let choices = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 290, height: 24))
        choices.addItems(withTitles: cards.map { "\($0.name) · \($0.path)" })
        alert.accessoryView = choices
        alert.addButton(withTitle: L("Mostra le anteprime"))
        alert.addButton(withTitle: L("Annulla")).keyEquivalent = "\u{1b}"
        return alert.runModal() == .alertFirstButtonReturn ? cards[choices.indexOfSelectedItem] : nil
    }

    private func mountedCards(python: String, mount: String?) throws -> [MountedCard] {
        let arguments = [installation.payload.pythonRuntime.path, "--list-cards"] + (mount.map { [$0] } ?? [])
        let result = try runCommand(python, arguments)
        guard result.status == 0 else { throw InstallerError(result.text) }
        return try JSONDecoder().decode([MountedCard].self, from: result.output)
    }

    private func start(python: String, arguments: [String]) throws {
        let fm = FileManager.default
        try fm.createDirectory(at: installation.logs, withIntermediateDirectories: true)
        let logURL = installation.logs.appendingPathComponent("launcher.log")
        if !fm.fileExists(atPath: logURL.path) { _ = fm.createFile(atPath: logURL.path, contents: nil) }
        let log = try FileHandle(forWritingTo: logURL)
        defer { try? log.close() }
        try log.seekToEnd()
        // The dashboard must still be available after the installer or disk image closes.
        let runtime = try installation.payload.install(under: installation.storage)
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = ["-u", runtime.appendingPathComponent("LightCraft Importer.pyz").path] + arguments
        process.environment = ProcessInfo.processInfo.environment.merging(
            ["LIGHTCRAFT_PROJECT_ROOT": installation.project.path]) { _, value in value }
        process.standardOutput = log
        process.standardError = log
        try process.run()
    }

    private func chooseDirectory(title: String, hint: String, initial: URL?) -> URL? {
        let panel = NSOpenPanel()
        panel.title = title
        panel.message = hint
        panel.directoryURL = initial ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Pictures")
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        panel.prompt = L("Scegli")
        return panel.runModal() == .OK ? panel.url : nil
    }

    private func makeAlert(_ title: String, _ text: String) -> NSAlert {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = text
        alert.icon = ImporterIcon.image()
        return alert
    }

    private func message(_ title: String, _ text: String) {
        let alert = makeAlert(title, text)
        alert.addButton(withTitle: "OK")
        alert.runModal()
    }
}

@main
private struct ImporterApplication {
    static func main() {
        let home = FileManager.default.homeDirectoryForCurrentUser
        guard let resources = Bundle.main.resourceURL else { exit(1) }
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ImporterBuildInfo.current.version ?? "—"
        let installation = ImporterInstallation(
            project: home.appendingPathComponent("Pictures/LightCraft"),
            storage: home.appendingPathComponent("Library/Application Support/LightCraft Importer"),
            agentDirectory: home.appendingPathComponent("Library/LaunchAgents"),
            label: "eu.one-sys.lightcraft.sd-watcher",
            domain: "gui/\(getuid())",
            payload: RuntimePayload(directory: resources.appendingPathComponent("Runtime"), version: version)
        )
        if CommandLine.arguments.dropFirst().first == "--check" {
            guard let python = pythonInterpreter(), let result = try? runCommand(python, [installation.payload.pythonRuntime.path, "--version"]),
                  result.status == 0 else { exit(1) }
            print("LightCraft Importer \(result.text.trimmingCharacters(in: .whitespacesAndNewlines)) · \(python)")
            return
        }
        let app = NSApplication.shared
        let delegate = ImporterLauncher(installation: installation)
        app.setActivationPolicy(.regular)
        app.applicationIconImage = ImporterIcon.image()
        app.delegate = delegate
        app.run()
    }
}
