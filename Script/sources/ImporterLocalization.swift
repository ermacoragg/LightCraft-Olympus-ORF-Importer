import Foundation

enum ImporterLanguage: String, CaseIterable {
    case it, en, fr, de

    var name: String {
        switch self {
        case .it: return "Italiano"
        case .en: return "English"
        case .fr: return "Français"
        case .de: return "Deutsch"
        }
    }

    var locale: Locale { Locale(identifier: rawValue) }

    static var systemDefault: Self {
        Locale.preferredLanguages.lazy.compactMap {
            Self(rawValue: String($0.prefix(2)))
        }.first ?? .en
    }
}

enum ImporterLocalization {
    static let directory: URL = {
        let environment = ProcessInfo.processInfo.environment
        if let configured = environment["LIGHTCRAFT_PREFERENCES_DIR"] {
            return URL(fileURLWithPath: configured, isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/LightCraft Importer", isDirectory: true)
    }()

    static let runtime: URL = {
        if let bundle = Bundle.main.resourceURL?.appendingPathComponent("Runtime"),
           FileManager.default.fileExists(atPath: bundle.appendingPathComponent("Localizations.json").path) {
            return bundle
        }
        return Bundle.main.executableURL?.deletingLastPathComponent()
            ?? URL(fileURLWithPath: CommandLine.arguments[0]).deletingLastPathComponent()
    }()

    private static let preference = directory.appendingPathComponent("interface-language")
    private static let translations: [String: [String: String]] = {
        let catalog = runtime.appendingPathComponent("Localizations.json")
        guard let data = try? Data(contentsOf: catalog) else { return [:] }
        return (try? JSONDecoder().decode([String: [String: String]].self, from: data)) ?? [:]
    }()

    static var savedLanguage: ImporterLanguage? {
        guard let text = try? String(contentsOf: preference, encoding: .utf8) else { return nil }
        return ImporterLanguage(rawValue: text.trimmingCharacters(in: .whitespacesAndNewlines))
    }

    private(set) static var language = savedLanguage ?? ImporterLanguage.systemDefault

    static func choose(_ selected: ImporterLanguage) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try selected.rawValue.write(to: preference, atomically: true, encoding: .utf8)
        language = selected
    }

    static func format(_ key: String, _ arguments: [String]) -> String {
        let text = translations[language.rawValue]?[key] ?? key
        if arguments.isEmpty { return text }
        return String(format: text, locale: language.locale, arguments: arguments)
    }
}

func L(_ key: String, _ arguments: String...) -> String {
    ImporterLocalization.format(key, arguments)
}
