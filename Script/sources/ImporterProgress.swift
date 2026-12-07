import AppKit

private struct ProgressEvent: Decodable {
    let card: CardConfirmation?
    let phase: String?
    let total: Int?
    let archived: Int?
    let failed: Int?
    let remaining: Int?
    let hashed: Int?
    let deleted: Int?
    let batch: Int?
    let visible: Int?
    let batchTotal: Int?
    let batchBytes: Int64?
    let batchPID: pid_t?
    let batchFolder: String?
    let batchFile: String?
    let batchFinished: Bool?
    let batchCount: Int?
    let recoveredCount: Int?
    let queued: Int?
    let ready: Int?
    let slots: Int?
    let paused: Bool?
    let folders: [String: String]?
    let activity: [String]?
    let finished: Bool?
    let success: Bool?
    let detail: String?
    let detailTemplate: String?
    let detailArguments: [String]?
}

private struct ConversionBatch {
    var visible: Int
    var total: Int
    var bytes: Int64
    var pid: pid_t
    var folder: String
    var latestFile: String?
}

private final class MetricTrend: NSView {
    private let tintColor: NSColor
    private var values: [Double?] = []
    private let capacity = 60

    init(tintColor: NSColor) {
        self.tintColor = tintColor
        super.init(frame: .zero)
        toolTip = L("Ultimi 2 minuti · scala 0–100%")
    }

    required init?(coder: NSCoder) { nil }

    func append(_ value: Double?) {
        values.append(value)
        if values.count > capacity {
            values.removeFirst()
        }
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        let baseline = NSBezierPath()
        baseline.move(to: NSPoint(x: 0, y: 1))
        baseline.line(to: NSPoint(x: bounds.width, y: 1))
        NSColor.separatorColor.setStroke()
        baseline.stroke()

        let path = NSBezierPath()
        let step = bounds.width / CGFloat(capacity - 1)
        var connected = false
        for (index, value) in values.enumerated() {
            guard let value else {
                connected = false
                continue
            }
            let point = NSPoint(x: step * CGFloat(index + capacity - values.count),
                                y: 1 + max(0, min(value, 100)) * (bounds.height - 2) / 100)
            if connected {
                path.line(to: point)
            } else {
                path.move(to: point)
            }
            connected = true
        }
        path.lineWidth = 1.6
        tintColor.setStroke()
        path.stroke()
    }
}

private final class MetricCard: NSStackView {
    private let value = NSTextField(labelWithString: "—")
    private let detail = NSTextField(wrappingLabelWithString: "")
    private let trend: MetricTrend

    init(_ title: String, color: NSColor, help: String) {
        trend = MetricTrend(tintColor: color)
        super.init(frame: .zero)
        orientation = .vertical
        alignment = .leading
        spacing = 5
        edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 12)
        wantsLayer = true
        layer?.cornerRadius = 9
        layer?.backgroundColor = NSColor.tertiaryLabelColor.withAlphaComponent(0.08).cgColor
        toolTip = help
        let heading = NSTextField(labelWithString: title)
        heading.font = .systemFont(ofSize: 11, weight: .semibold)
        heading.textColor = .secondaryLabelColor
        value.font = .monospacedDigitSystemFont(ofSize: 24, weight: .semibold)
        detail.font = .systemFont(ofSize: 11)
        detail.textColor = .secondaryLabelColor
        detail.maximumNumberOfLines = 2
        for label in [heading, value, detail] {
            label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            addArrangedSubview(label)
        }
        addArrangedSubview(trend)
        NSLayoutConstraint.activate([
            trend.heightAnchor.constraint(equalToConstant: 19),
            trend.widthAnchor.constraint(equalTo: widthAnchor, constant: -24),
        ])
    }

    required init?(coder: NSCoder) { nil }

    func update(_ text: String, _ supportingText: String, trend sample: Double?, color: NSColor = .labelColor) {
        value.stringValue = text
        value.textColor = color
        detail.stringValue = supportingText
        trend.append(sample)
    }
}

private final class ProgressWindow: NSObject, NSApplicationDelegate {
    private let job: String
    private let logURL: URL
    private let importerPID: pid_t
    private let decisionURL: URL?
    private let started = ProcessInfo.processInfo.systemUptime
    private let input = FileHandle.standardInput
    private let decoder = JSONDecoder()
    private let metrics = ImporterMetrics()
    private let byteFormatter = ByteCountFormatter()
    private let clockFormatter = DateFormatter()

    private var buffer = Data()
    private var timer: Timer?
    private var lastSample = -Double.infinity
    private var samples: [pid_t: ProcessSample] = [:]
    private var batches: [Int: ConversionBatch] = [:]
    private var folders: [String: String] = [:]
    private var folderButtons: [NSButton] = []
    private let appMenu = ImporterAppMenu()
    private var activity: [String] = []
    private var activityChanged = false
    private var finished = false
    private var hasTotal = false
    private var archiveCount = 0
    private var archiveStarted: TimeInterval?
    private var recoveredTotal = 0
    private var batchSummary = ""
    private var queueSummary = ""
    private var cardAlert: NSAlert?
    private var cardSelection: SDPhotoSelectionController?

    private let window = NSWindow(
        contentRect: NSRect(x: 0, y: 0, width: 846, height: 640),
        styleMask: [.titled, .closable, .miniaturizable, .resizable],
        backing: .buffered,
        defer: false
    )
    private let phase = NSTextField(labelWithString: L("Avvio dell’importer…"))
    private let progress = NSProgressIndicator()
    private let counts = NSTextField(labelWithString: L("In attesa del conteggio degli ORF"))
    private let cpu = MetricCard(L("CPU · SISTEMA"), color: .systemBlue, help: L("Utilizzo medio di tutti i core nell’ultimo intervallo."))
    private let gpu = MetricCard(L("GPU · SISTEMA"), color: .systemPurple, help: L("Utilizzo complessivo riportato dal driver. La memoria GPU è condivisa."))
    private let ram = MetricCard(L("MEMORIA"), color: .systemTeal, help: L("Stima della RAM in uso da memoria anonima non eliminabile, cablata e compressa."))
    private let swap = MetricCard("SWAP", color: .systemOrange, help: L("Uso corrente e variazione rispetto alla prima lettura del job."))
    private let disk = NSTextField(labelWithString: "")
    private let queue = NSTextField(labelWithString: L("In attesa dei lotti"))
    private let conversion = NSTextField(wrappingLabelWithString: "")
    private let detail = NSTextField(labelWithString: "")
    private let activityView = NSTextView()
    private let elapsed = NSTextField(labelWithString: "00:00")

    init(job: String, logPath: String, importerPID: pid_t, decisionPath: String?) {
        self.job = job
        self.logURL = URL(fileURLWithPath: logPath)
        self.importerPID = importerPID
        decisionURL = decisionPath.map { URL(fileURLWithPath: $0) }
        super.init()
        byteFormatter.countStyle = .memory
        byteFormatter.allowsNonnumericFormatting = false
        clockFormatter.dateFormat = "HH:mm:ss"
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        appMenu.install()
        window.title = "LightCraft Importer"
        window.contentMinSize = NSSize(width: 710, height: 600)
        window.center()

        phase.font = .systemFont(ofSize: 22, weight: .semibold)
        phase.setAccessibilityIdentifier("importPhase")
        phase.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        progress.style = .bar
        progress.isIndeterminate = true
        progress.setAccessibilityLabel(L("Avanzamento elaborazione ORF"))
        progress.startAnimation(nil)
        counts.font = .monospacedDigitSystemFont(ofSize: 13, weight: .medium)
        for label in [disk, queue, conversion, detail, elapsed] {
            label.font = .systemFont(ofSize: 12)
            label.textColor = .secondaryLabelColor
            label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        }
        queue.font = .monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        conversion.font = .monospacedDigitSystemFont(ofSize: 11, weight: .regular)
        detail.lineBreakMode = .byTruncatingTail
        detail.isHidden = true

        let metricsRow = NSStackView(views: [cpu, gpu, ram, swap])
        metricsRow.distribution = .fillEqually
        metricsRow.spacing = 10
        let logButton = NSButton(title: L("Apri log"), target: self, action: #selector(openLog))
        folderButtons = ["Scheda SD", "Sorgente", "ORF", "Staging", "Archivio", "Libreria"].map { name in
            let button = NSButton(title: L(name), target: self, action: #selector(openFolder(_:)))
            button.identifier = NSUserInterfaceItemIdentifier(name)
            button.isEnabled = false
            button.isHidden = name == "Scheda SD" || name == "Sorgente"
            return button
        }
        let jobLabel = NSTextField(labelWithString: job)
        jobLabel.textColor = .secondaryLabelColor
        jobLabel.font = .monospacedSystemFont(ofSize: 11, weight: .regular)
        let toolbar = NSStackView(views: folderButtons + [logButton])
        toolbar.spacing = 6
        let footer = NSStackView(views: [toolbar, NSView(), jobLabel, elapsed])
        footer.spacing = 13

        let feedTitle = NSTextField(labelWithString: L("Attività recente"))
        feedTitle.font = .systemFont(ofSize: 13, weight: .semibold)
        let feed = makeFeed()
        let icon = NSImageView(image: ImporterIcon.image())
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.setAccessibilityLabel(L("Icona LightCraft Importer"))
        icon.widthAnchor.constraint(equalToConstant: 40).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 40).isActive = true
        let heading = NSStackView(views: [icon, phase])
        heading.spacing = 9
        heading.alignment = .centerY
        let content = NSStackView(views: [
            heading, progress, counts, detail, metricsRow, disk, queue, conversion, feedTitle, feed, footer,
        ])
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 10
        content.setCustomSpacing(14, after: counts)
        content.setCustomSpacing(16, after: disk)
        content.setCustomSpacing(16, after: conversion)
        content.translatesAutoresizingMaskIntoConstraints = false
        let wrapper = NSView()
        wrapper.addSubview(content)
        window.contentView = wrapper
        NSLayoutConstraint.activate([
            content.topAnchor.constraint(equalTo: wrapper.topAnchor, constant: 23),
            content.bottomAnchor.constraint(equalTo: wrapper.bottomAnchor, constant: -17),
            content.leadingAnchor.constraint(equalTo: wrapper.leadingAnchor, constant: 23),
            content.trailingAnchor.constraint(equalTo: wrapper.trailingAnchor, constant: -23),
            progress.widthAnchor.constraint(equalTo: content.widthAnchor),
            detail.widthAnchor.constraint(equalTo: content.widthAnchor),
            metricsRow.widthAnchor.constraint(equalTo: content.widthAnchor),
            conversion.widthAnchor.constraint(equalTo: content.widthAnchor),
            feed.widthAnchor.constraint(equalTo: content.widthAnchor),
            feed.heightAnchor.constraint(greaterThanOrEqualToConstant: 94),
            footer.widthAnchor.constraint(equalTo: content.widthAnchor),
        ])

        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        refresh()
        if !finished {
            let timer = Timer(timeInterval: 0.5, target: self, selector: #selector(refresh),
                              userInfo: nil, repeats: true)
            self.timer = timer
            RunLoop.main.add(timer, forMode: .common)
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    private func makeFeed() -> NSScrollView {
        let scroll = NSScrollView()
        scroll.borderType = .bezelBorder
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        activityView.isEditable = false
        activityView.isRichText = false
        activityView.isHorizontallyResizable = false
        activityView.isVerticallyResizable = true
        activityView.autoresizingMask = [.width]
        activityView.textContainer?.containerSize = NSSize(width: CGFloat.greatestFiniteMagnitude,
                                                            height: CGFloat.greatestFiniteMagnitude)
        activityView.textContainer?.widthTracksTextView = true
        activityView.textContainerInset = NSSize(width: 10, height: 9)
        activityView.font = .monospacedSystemFont(ofSize: 11, weight: .regular)
        activityView.string = L("In attesa di attività…")
        scroll.documentView = activityView
        scroll.setAccessibilityLabel(L("Ultimi eventi del job"))
        return scroll
    }

    @objc private func openLog() {
        NSWorkspace.shared.open(logURL)
    }

    @objc private func openFolder(_ sender: NSButton) {
        guard let key = sender.identifier?.rawValue, let path = folders[key] else { return }
        let url = URL(fileURLWithPath: path, isDirectory: true)
        if FileManager.default.fileExists(atPath: path) {
            NSWorkspace.shared.open(url)
        } else if key == "Staging" {
            NSWorkspace.shared.open(url.deletingLastPathComponent())
        }
    }

    @objc private func refresh() {
        let now = ProcessInfo.processInfo.systemUptime
        let seconds = Int(now - started)
        elapsed.stringValue = String(format: "%02d:%02d", seconds / 60, seconds % 60)

        // Snapshot liveness first so the final drain includes all the parent’s writes.
        let importerExited = getppid() != importerPID
        do {
            while let chunk = try input.read(upToCount: 65_536), !chunk.isEmpty {
                buffer.append(chunk)
                while let newline = buffer.firstIndex(of: 10) {
                    let line = Data(buffer[..<newline])
                    buffer.removeSubrange(...newline)
                    if let event = try? decoder.decode(ProgressEvent.self, from: line) {
                        apply(event)
                    }
                }
            }
        } catch {
            finish(L("Avanzamento non disponibile"), success: false)
        }

        if importerExited && !finished {
            finish(L("Esecuzione interrotta"), success: false)
            showDetail(L("Consulta il log per l’ultimo stato registrato."))
        }

        if now - lastSample >= 2 && (!finished || lastSample == -Double.infinity) {
            lastSample = now
            let staging = folders["Staging"].map {
                URL(fileURLWithPath: $0, isDirectory: true).deletingLastPathComponent()
            }
            samples = metrics.processes([importerPID] + batches.values.map(\.pid))
            updateMetrics(metrics.sample(diskURL: staging ?? logURL.deletingLastPathComponent()))
        }
        if activityChanged {
            activityView.string = activity.reversed().joined(separator: "\n")
            activityChanged = false
        }
        updateConversions(now: now)
    }

    private func apply(_ event: ProgressEvent) {
        if let message = event.phase {
            phase.stringValue = L(message)
        }
        if let card = event.card {
            confirmCard(card)
        }
        if let total = event.total, let archived = event.archived,
           let failed = event.failed, let remaining = event.remaining {
            archiveCount = archived
            let handled = archived + failed
            counts.stringValue =
                L("Archiviati %@/%@   ·   Errori %@   ·   Da completare %@",
                  String(archived), String(total), String(failed), String(remaining))
            if let hashed = event.hashed, let deleted = event.deleted {
                counts.stringValue += "   ·   " + L("DNG con hash in attesa %@   ·   File accessori rimossi %@", String(hashed), String(deleted))
            }
            if total > 0 {
                hasTotal = true
                progress.stopAnimation(nil)
                progress.isIndeterminate = false
                progress.maxValue = Double(total)
                progress.doubleValue = Double(handled)
                progress.setAccessibilityValue(L("%@ di %@ ORF elaborati", String(handled), String(total)))
            }
        }
        if let count = event.batchCount, let recovered = event.recoveredCount {
            if archiveStarted == nil {
                archiveStarted = ProcessInfo.processInfo.systemUptime
            }
            recoveredTotal += recovered
            batchSummary = L("Lotti Adobe %@   ·   Checkpoint recuperati %@", String(count), String(recoveredTotal))
        }
        if let queued = event.queued, let ready = event.ready, let slots = event.slots {
            queueSummary = L("In coda %@   ·   Pronti %@   ·   Slot Adobe %@", String(queued), String(ready), String(slots))
            if event.paused == true {
                queueSummary += "   ·   " + L("Adobe in pausa per memoria")
            }
        }
        if let paths = event.folders {
            folders.merge(paths) { _, latest in latest }
            for button in folderButtons {
                guard let key = button.identifier?.rawValue else { continue }
                button.isEnabled = folders[key] != nil
                if key == "Scheda SD" || key == "Sorgente" {
                    button.isHidden = folders[key] == nil
                }
                button.toolTip = folders[key]
            }
        }
        if let batch = event.batch {
            if event.batchFinished == true {
                batches.removeValue(forKey: batch)
            } else if let visible = event.visible, let total = event.batchTotal,
                      let pid = event.batchPID, let folder = event.batchFolder {
                if let file = event.batchFile, file != batches[batch]?.latestFile {
                    appendActivity(L("DNG visibile · lotto %@", String(batch)), file, "")
                }
                batches[batch] = ConversionBatch(visible: visible, total: total, bytes: event.batchBytes ?? 0,
                                                 pid: pid, folder: folder, latestFile: event.batchFile)
            }
        }
        if let item = event.activity, item.count == 3 {
            appendActivity(L(item[0]), item[1], L(item[2]))
        }
        if event.finished == true {
            finish(phase.stringValue, success: event.success == true)
            let summary = event.detailTemplate.map {
                ImporterLocalization.format($0, event.detailArguments ?? [])
            }
            showDetail(summary ?? event.detail.map { L($0) })
        }
    }

    private func confirmCard(_ card: CardConfirmation) {
        guard decisionURL != nil, cardAlert == nil, cardSelection == nil, !card.items.isEmpty else { return }
        let controller = SDPhotoSelectionController(card: card)
        guard let sheet = controller.window else { return }
        cardSelection = controller
        window.beginSheet(sheet) { response in
            self.cardSelection = nil
            guard !self.finished else { return }
            if response == .OK, let ids = controller.result {
                self.confirmReplacement(ids)
            } else {
                self.sendCardDecision(mode: "cancel", ids: [])
            }
        }
    }

    private func confirmReplacement(_ ids: [Int]) {
        let alert = NSAlert()
        alert.messageText = L("Come gestire le foto già importate?")
        alert.icon = ImporterIcon.image()
        alert.informativeText = L("%@ foto selezionate. La sostituzione aggiorna le foto già catalogate e conserva una copia del DNG precedente. Gli originali nella sorgente restano intatti.",
                                  String(ids.count))
        alert.addButton(withTitle: L("Importa solo i nuovi"))
        alert.addButton(withTitle: L("Sovrascrivi i già importati")).keyEquivalent = ""
        alert.addButton(withTitle: L("Annulla")).keyEquivalent = "\u{1b}"
        cardAlert = alert
        alert.beginSheetModal(for: window) { response in
            self.cardAlert = nil
            guard !self.finished else { return }
            switch response {
            case .alertFirstButtonReturn:
                self.sendCardDecision(mode: "new", ids: ids)
            case .alertSecondButtonReturn:
                self.sendCardDecision(mode: "replace", ids: ids)
            default:
                self.sendCardDecision(mode: "cancel", ids: [])
            }
        }
    }

    private func sendCardDecision(mode: String, ids: [Int]) {
        guard let decisionURL else { return }
        do {
            let packet = try JSONSerialization.data(withJSONObject: ["mode": mode, "ids": ids])
            try packet.write(to: decisionURL, options: .atomic)
            if mode != "cancel" {
                phase.stringValue = L("Preparazione delle foto selezionate…")
            }
        } catch {
            showDetail(L("La conferma non è stata trasmessa all’importer."))
        }
    }

    private func appendActivity(_ operation: String, _ path: String, _ note: String) {
        let parts = [clockFormatter.string(from: Date()), operation, path, note]
        let line = parts.filter { !$0.isEmpty }.joined(separator: "   ·   ")
        activity.append(line.replacingOccurrences(of: "\n", with: "⏎").replacingOccurrences(of: "\r", with: ""))
        if activity.count > 60 {
            activity.removeFirst(activity.count - 60)
        }
        activityChanged = true
    }

    private func updateConversions(now: TimeInterval) {
        let speedText = archiveStarted.flatMap { start -> String? in
            guard now - start >= 15 else { return nil }
            let rate = Double(archiveCount) * 60 / (now - start)
            return L("%@ ORF archiviati/min", String(format: "%.1f", locale: ImporterLocalization.language.locale, rate))
        } ?? ""
        let parts = [batchSummary, finished ? "" : queueSummary, speedText]
        queue.stringValue = parts.allSatisfy(\.isEmpty)
            ? (finished ? "" : L("In attesa dei lotti"))
            : parts.filter { !$0.isEmpty }.joined(separator: "   ·   ")

        let active = batches.keys.sorted().compactMap { number -> String? in
            guard let batch = batches[number] else { return nil }
            let sample = samples[batch.pid]
            return L("Lotto %@   %@/%@ DNG   %@", String(number), String(batch.visible), String(batch.total), bytes(batch.bytes))
                + "   PID \(batch.pid)   CPU \(percent(sample?.cpu))   RSS \(bytes(sample?.residentBytes))"
                + (batch.latestFile.map { "   \($0)" } ?? "")
        }
        conversion.stringValue = active.joined(separator: "\n")
        conversion.isHidden = active.isEmpty
        conversion.toolTip = batches.keys.sorted().compactMap { batches[$0]?.folder }.joined(separator: "\n")
    }

    private func updateMetrics(_ host: HostSample) {
        let importer = samples[importerPID]
        cpu.update(percent(host.cpu), L("%@ core · Importer RSS %@", String(metrics.coreCount), bytes(importer?.residentBytes)),
                   trend: host.cpu)
        gpu.update(host.gpu.map { "\($0)%" } ?? "—",
                   "Renderer \(host.gpuRenderer.map { "\($0)%" } ?? "—") · Tiler \(host.gpuTiler.map { "\($0)%" } ?? "—")",
                   trend: host.gpu.map(Double.init))
        let pressureColor: NSColor
        switch host.pressure {
        case "Critica": pressureColor = .systemRed
        case "Elevata": pressureColor = .systemOrange
        default: pressureColor = .labelColor
        }
        ram.update(bytes(host.memoryBytes),
                   L("/ %@ · Pressione %@", bytes(metrics.memoryCapacity), host.pressure.map { L($0).lowercased() } ?? "—"),
                   trend: utilization(host.memoryBytes, capacity: metrics.memoryCapacity), color: pressureColor)
        let swapDelta = host.swapDelta.map { delta in
            "\(delta < 0 ? "−" : "+")\(bytes(abs(delta)))"
        } ?? "—"
        swap.update(bytes(host.swapBytes), L("/ %@ allocati · Δ %@", bytes(host.swapTotal), swapDelta),
                    trend: utilization(host.swapBytes, capacity: host.swapTotal))
        disk.stringValue = [L("Spazio libero staging %@", bytes(host.diskFree)),
                            L("RAM compressa %@", bytes(host.compressedBytes)),
                            L("RAM cablata %@", bytes(host.wiredBytes)),
                            L("RAM condivisa GPU %@", bytes(host.gpuSharedBytes))].joined(separator: "   ·   ")
    }

    private func utilization(_ used: Int64?, capacity: Int64?) -> Double? {
        guard let used, let capacity, capacity > 0 else { return nil }
        return 100 * Double(used) / Double(capacity)
    }

    private func bytes(_ amount: Int64?) -> String {
        amount.map { byteFormatter.string(fromByteCount: $0) } ?? "—"
    }

    private func percent(_ amount: Double?) -> String {
        amount.map { String(format: "%.0f%%", $0) } ?? "—"
    }

    private func showDetail(_ message: String?) {
        detail.stringValue = message ?? ""
        detail.toolTip = message
        detail.isHidden = message?.isEmpty ?? true
    }

    private func finish(_ message: String, success: Bool) {
        finished = true
        if let selection = cardSelection, let sheet = selection.window {
            selection.stopThumbnails()
            window.endSheet(sheet, returnCode: .cancel)
        }
        if let alert = cardAlert {
            window.endSheet(alert.window, returnCode: .alertThirdButtonReturn)
        }
        timer?.invalidate()
        phase.stringValue = message
        phase.textColor = success ? .labelColor : .systemOrange
        batches.removeAll()
        progress.stopAnimation(nil)
        if !hasTotal {
            progress.isIndeterminate = false
            progress.doubleValue = 0
        }
    }
}

@main
private struct ImporterProgressApp {
    static func main() {
        let arguments = CommandLine.arguments
        guard (4...5).contains(arguments.count), let importerPID = pid_t(arguments[3]) else { return }
        let app = NSApplication.shared
        let delegate = ProgressWindow(job: arguments[1], logPath: arguments[2], importerPID: importerPID,
                                      decisionPath: arguments.count == 5 ? arguments[4] : nil)
        app.setActivationPolicy(.regular)
        app.applicationIconImage = ImporterIcon.image()
        app.delegate = delegate
        app.run()
    }
}
