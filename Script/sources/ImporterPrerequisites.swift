import AppKit

struct ImporterPrerequisites {
    let python: String?

    static let adobeExecutable = "/Applications/Adobe DNG Converter.app/Contents/MacOS/Adobe DNG Converter"
    static let lightCraftExecutable = "/Applications/LightCraft.app/Contents/MacOS/LightCraft"

    struct Requirement {
        let name: String
        let available: Bool
        let download: URL

        var status: String { "\(available ? "✓" : "✗")  \(name) — \(available ? L("disponibile") : L("da installare"))" }
    }

    var requirements: [Requirement] {
        [
            Requirement(name: "Adobe DNG Converter", available: FileManager.default.isExecutableFile(atPath: Self.adobeExecutable),
                        download: URL(string: "https://helpx.adobe.com/camera-raw/desktop/dng-and-file-formats/adobe-dng-converter.html")!),
            Requirement(name: "LightCraft", available: FileManager.default.isExecutableFile(atPath: Self.lightCraftExecutable),
                        download: URL(string: "https://github.com/storytold/lightcraft/releases/latest")!),
            Requirement(name: "Python 3.10+", available: python != nil,
                        download: URL(string: "https://www.python.org/downloads/macos/")!)
        ]
    }

    static func checkBeforeSetup() -> String? {
        let defaults = UserDefaults.standard
        let reviewedKey = "PrerequisitesReviewed"
        while true {
            let check = Self(python: pythonInterpreter())
            let requirements = check.requirements
            let missing = requirements.filter { !$0.available }
            if missing.isEmpty && defaults.bool(forKey: reviewedKey) { return check.python }

            let alert = NSAlert()
            alert.messageText = L("Prerequisiti di LightCraft Importer")
            alert.informativeText = requirements.map(\.status).joined(separator: "\n") + "\n\n"
                + L("Adobe DNG Converter converte gli ORF in DNG. Installa Adobe DNG Converter e LightCraft in Applicazioni. Per Python è sufficiente l’installazione standard, senza pacchetti pip.")
            alert.icon = ImporterIcon.image()
            alert.alertStyle = missing.isEmpty ? .informational : .warning
            alert.addButton(withTitle: missing.isEmpty ? L("Continua") : L("Verifica di nuovo"))

            let links = NSStackView()
            links.orientation = .vertical
            links.alignment = .leading
            links.spacing = 4
            let actions = DownloadLinks()
            for requirement in missing {
                let button = NSButton(title: L("Scarica %@…", requirement.name), target: actions,
                                      action: #selector(DownloadLinks.open(_:)))
                button.identifier = NSUserInterfaceItemIdentifier(requirement.download.absoluteString)
                links.addArrangedSubview(button)
            }
            if !missing.isEmpty {
                alert.accessoryView = links
                alert.addButton(withTitle: L("Chiudi")).keyEquivalent = "\u{1b}"
            }
            let response = withExtendedLifetime(actions) { alert.runModal() }
            guard response == .alertFirstButtonReturn else { return nil }
            if missing.isEmpty {
                defaults.set(true, forKey: reviewedKey)
                return check.python
            }
        }
    }
}

private final class DownloadLinks: NSObject {
    @objc func open(_ sender: NSButton) {
        guard let address = sender.identifier?.rawValue, let url = URL(string: address) else { return }
        NSWorkspace.shared.open(url)
    }
}
