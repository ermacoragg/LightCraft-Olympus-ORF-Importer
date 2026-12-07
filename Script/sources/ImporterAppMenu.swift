import AppKit

struct ImporterBuildInfo: Decodable {
    let version: String?
    let build: String?
    let channel: String?
    let projectURL: String?
    let licenseName: String?
    let licenseURL: String?

    static let current: Self = {
        let file = ImporterLocalization.runtime.appendingPathComponent("BuildInfo.json")
        if let bytes = try? Data(contentsOf: file),
           let metadata = try? JSONDecoder().decode(Self.self, from: bytes) {
            return metadata
        }
        return Self(version: Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String,
                    build: Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String,
                    channel: nil, projectURL: nil, licenseName: nil, licenseURL: nil)
    }()

    private func secureURL(_ value: String?) -> URL? {
        guard let value, let url = URL(string: value), url.scheme == "https",
              url.host != nil, url.user == nil, url.password == nil else { return nil }
        return url
    }

    var project: URL? { secureURL(projectURL) }

    var license: URL? {
        if let link = secureURL(licenseURL) { return link }
        let bundled = ImporterLocalization.runtime.appendingPathComponent("LICENSE")
        return FileManager.default.fileExists(atPath: bundled.path) ? bundled : nil
    }
}

final class ImporterAppMenu: NSObject {
    private let appName = "LightCraft Importer"
    var didChangeLanguage: (() -> Void)?

    func install() {
        let menu = NSMenu(title: appName)
        let item = NSMenuItem(title: appName, action: nil, keyEquivalent: "")
        let appMenu = NSMenu(title: appName)
        menu.addItem(item)
        item.submenu = appMenu

        let about = NSMenuItem(title: L("Informazioni su %@", appName), action: #selector(showAbout), keyEquivalent: "")
        about.target = self
        appMenu.addItem(about)

        if didChangeLanguage != nil {
            let item = NSMenuItem(title: L("Lingua"), action: nil, keyEquivalent: "")
            let languages = NSMenu(title: L("Lingua"))
            for language in ImporterLanguage.allCases {
                let choice = NSMenuItem(title: language.name, action: #selector(changeLanguage(_:)), keyEquivalent: "")
                choice.representedObject = language.rawValue
                choice.state = ImporterLocalization.language == language ? .on : .off
                choice.target = self
                languages.addItem(choice)
            }
            item.submenu = languages
            appMenu.addItem(item)
        }

        appMenu.addItem(.separator())
        let quit = NSMenuItem(title: L("Esci da %@", appName), action: #selector(NSApplication.terminate(_:)),
                              keyEquivalent: "q")
        quit.target = NSApp
        appMenu.addItem(quit)
        NSApp.mainMenu = menu
    }

    @objc private func changeLanguage(_ item: NSMenuItem) {
        guard let code = item.representedObject as? String, let language = ImporterLanguage(rawValue: code) else { return }
        selectLanguage(language)
    }

    func selectLanguage(_ language: ImporterLanguage) {
        do {
            try ImporterLocalization.choose(language)
            didChangeLanguage?()
            install()
        } catch {
            let alert = NSAlert(error: error)
            alert.runModal()
        }
    }

    @objc func showAbout() {
        let info = ImporterBuildInfo.current
        let alert = NSAlert()
        alert.icon = ImporterIcon.image()
        alert.messageText = appName
        let version = [info.version ?? "—", info.channel].compactMap { $0 }.joined(separator: " ")
        var lines = [
            L("Versione %@ · Build %@", version, info.build ?? "—"),
            L("Companion indipendente per LightCraft su macOS."),
        ]
        lines.append(info.licenseName.map { L("Licenza: %@", $0) } ?? L("Licenza del progetto da confermare."))
        if info.project == nil { lines.append(L("Repository GitHub in preparazione.")) }
        alert.informativeText = lines.joined(separator: "\n\n")
        var links: [URL] = []
        alert.addButton(withTitle: L("Chiudi"))
        if let project = info.project {
            alert.addButton(withTitle: L("Progetto GitHub")).keyEquivalent = ""
            links.append(project)
        }
        if let license = info.license {
            alert.addButton(withTitle: L("Leggi la licenza")).keyEquivalent = ""
            links.append(license)
        }
        let index = alert.runModal().rawValue - NSApplication.ModalResponse.alertSecondButtonReturn.rawValue
        if links.indices.contains(index) { NSWorkspace.shared.open(links[index]) }
    }
}
