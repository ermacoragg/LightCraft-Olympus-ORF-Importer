import AppKit
import ImageIO

struct SDPhoto: Decodable {
    let id: Int
    let path: String
    let name: String
    let jpegPath: String?
    let date: String
    let time: String
}

struct CardConfirmation: Decodable {
    let name: String
    let items: [SDPhoto]
    let kind: String?
}

struct SDSelection {
    let groups: [[SDPhoto]]
    let dates: [String]
    let all: Set<Int>
    private(set) var chosen: Set<Int>

    init(_ photos: [SDPhoto]) {
        let grouped = Dictionary(grouping: photos, by: \.date)
        dates = grouped.keys.sorted(by: >)
        groups = dates.map { day in
            grouped[day, default: []].sorted {
                ($0.time, $0.name, $0.id) < ($1.time, $1.name, $1.id)
            }
        }
        all = Set(photos.map(\.id))
        chosen = all
    }

    mutating func setAll(_ selected: Bool) {
        chosen = selected ? all : []
    }

    mutating func toggle(_ id: Int) {
        if chosen.remove(id) == nil && all.contains(id) {
            chosen.insert(id)
        }
    }

    mutating func toggleDate(_ section: Int) {
        let ids = Set(groups[section].map(\.id))
        if ids.isSubset(of: chosen) {
            chosen.subtract(ids)
        } else {
            chosen.formUnion(ids)
        }
    }

    func count(in section: Int) -> Int {
        groups[section].reduce(0) { $0 + (chosen.contains($1.id) ? 1 : 0) }
    }
}

final class SDThumbnailLoader {
    let work = OperationQueue()
    let cache = NSCache<NSNumber, NSImage>()

    init() {
        work.name = L("Anteprime scheda SD")
        work.maxConcurrentOperationCount = 2
        work.qualityOfService = .userInitiated
        cache.totalCostLimit = 64 * 1024 * 1024
    }

    static func thumbnail(for photo: SDPhoto) -> CGImage? {
        if let jpegPath = photo.jpegPath, let thumbnail = thumbnail(at: jpegPath, fromFullImage: true) {
            return thumbnail
        }
        return thumbnail(at: photo.path, fromFullImage: false)
    }

    private static func thumbnail(at path: String, fromFullImage: Bool) -> CGImage? {
        let options: [CFString: Any] = [
            kCGImageSourceThumbnailMaxPixelSize: 480,
            kCGImageSourceCreateThumbnailFromImageAlways: fromFullImage,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCache: false,
        ]
        guard let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL,
                                                     [kCGImageSourceShouldCache: false] as CFDictionary)
        else { return nil }
        return CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
    }
}

private final class SDPhotoItem: NSCollectionViewItem {
    private let picture = NSImageView()
    private let checkbox = NSButton(checkboxWithTitle: "", target: nil, action: nil)
    private let time = NSTextField(labelWithString: "")
    private var request: Operation?
    private(set) var photoID: Int?
    var onToggle: ((Int) -> Void)?

    override func loadView() {
        view = NSView(frame: .zero)
        view.wantsLayer = true
        view.layer?.cornerRadius = 9
        view.layer?.backgroundColor = NSColor.controlBackgroundColor.cgColor
        view.layer?.borderWidth = 1

        picture.wantsLayer = true
        picture.layer?.cornerRadius = 6
        picture.layer?.masksToBounds = true
        picture.layer?.backgroundColor = NSColor.quaternaryLabelColor.withAlphaComponent(0.08).cgColor
        picture.imageScaling = .scaleProportionallyUpOrDown
        picture.addGestureRecognizer(NSClickGestureRecognizer(target: self, action: #selector(toggle)))
        checkbox.target = self
        checkbox.action = #selector(toggle)
        checkbox.font = .systemFont(ofSize: 12, weight: .medium)
        checkbox.cell?.lineBreakMode = .byTruncatingMiddle
        checkbox.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        time.font = .monospacedDigitSystemFont(ofSize: 10, weight: .regular)
        time.textColor = .secondaryLabelColor

        for child in [picture, checkbox, time] {
            child.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(child)
        }
        NSLayoutConstraint.activate([
            picture.topAnchor.constraint(equalTo: view.topAnchor, constant: 7),
            picture.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 7),
            picture.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -7),
            picture.bottomAnchor.constraint(equalTo: view.bottomAnchor, constant: -41),
            checkbox.topAnchor.constraint(equalTo: picture.bottomAnchor, constant: 4),
            checkbox.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 6),
            checkbox.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -5),
            time.topAnchor.constraint(equalTo: checkbox.bottomAnchor, constant: 1),
            time.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 10),
        ])
    }

    override func prepareForReuse() {
        super.prepareForReuse()
        stopThumbnail()
        photoID = nil
        onToggle = nil
    }

    func stopThumbnail() {
        request?.cancel()
        request = nil
    }

    func configure(_ photo: SDPhoto, checked: Bool, loader: SDThumbnailLoader) {
        _ = view
        stopThumbnail()
        photoID = photo.id
        view.toolTip = photo.path
        checkbox.title = photo.name
        checkbox.setAccessibilityLabel(L("Seleziona %@", photo.name))
        time.stringValue = photo.time
        picture.image = NSImage(systemSymbolName: "photo", accessibilityDescription: L("Anteprima in caricamento"))
        picture.contentTintColor = .tertiaryLabelColor
        picture.toolTip = nil
        setChecked(checked)
        let key = NSNumber(value: photo.id)
        if let cached = loader.cache.object(forKey: key) {
            picture.image = cached
            return
        }

        let operation = BlockOperation()
        operation.addExecutionBlock { [weak self, weak operation, weak loader] in
            guard let operation, !operation.isCancelled else { return }
            let image = autoreleasepool { SDThumbnailLoader.thumbnail(for: photo) }
            guard !operation.isCancelled else { return }
            DispatchQueue.main.async { [weak self, weak loader] in
                guard let self, self.photoID == photo.id else { return }
                if let image {
                    let preview = NSImage(cgImage: image, size: .zero)
                    loader?.cache.setObject(preview, forKey: key, cost: image.bytesPerRow * image.height)
                    self.picture.image = preview
                } else {
                    self.picture.image = NSImage(systemSymbolName: "photo.badge.exclamationmark",
                                                 accessibilityDescription: L("Anteprima non disponibile"))
                    self.picture.toolTip = L("Anteprima non disponibile")
                }
            }
        }
        request = operation
        loader.work.addOperation(operation)
    }

    func setChecked(_ value: Bool) {
        checkbox.state = value ? .on : .off
        view.layer?.borderColor = (value ? NSColor.controlAccentColor.withAlphaComponent(0.55)
                                        : NSColor.separatorColor).cgColor
    }

    @objc private func toggle() {
        if let photoID {
            onToggle?(photoID)
        }
    }
}

private final class SDDateHeader: NSView, NSCollectionViewElement {
    var section: Int?
    var onToggle: ((Int) -> Void)?
    private let checkbox = NSButton(checkboxWithTitle: "", target: nil, action: nil)

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
        checkbox.allowsMixedState = true
        checkbox.font = .systemFont(ofSize: 14, weight: .semibold)
        checkbox.target = self
        checkbox.action = #selector(toggle)
        checkbox.translatesAutoresizingMaskIntoConstraints = false
        addSubview(checkbox)
        NSLayoutConstraint.activate([
            checkbox.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 8),
            checkbox.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }

    required init?(coder: NSCoder) { nil }

    func update(day: String, selected: Int, total: Int) {
        checkbox.title = "\(day)   ·   \(selected)/\(total)"
        checkbox.state = selected == total ? .on : selected == 0 ? .off : .mixed
        checkbox.setAccessibilityLabel(L("Seleziona il gruppo del %@", day))
    }

    @objc private func toggle() {
        if let section {
            onToggle?(section)
        }
    }
}

final class SDPhotoSelectionController: NSWindowController, NSCollectionViewDataSource, NSCollectionViewDelegate {
    private static let cellID = NSUserInterfaceItemIdentifier("SDPhotoItem")
    private static let dateID = NSUserInterfaceItemIdentifier("SDDateHeader")
    private let gallery = NSCollectionView()
    private let layout = NSCollectionViewFlowLayout()
    private let summary = NSTextField(labelWithString: "")
    private let all = NSButton(title: L("Seleziona tutte"), target: nil, action: nil)
    private let none = NSButton(title: L("Deseleziona tutte"), target: nil, action: nil)
    private let next = NSButton(title: L("Continua"), target: nil, action: nil)
    private let loader = SDThumbnailLoader()
    private let headers = NSHashTable<SDDateHeader>.weakObjects()
    private let parser = DateFormatter()
    private let dateLabel = DateFormatter()
    private var selection: SDSelection
    private(set) var result: [Int]?

    init(card: CardConfirmation) {
        selection = SDSelection(card.items)
        super.init(window: NSWindow(contentRect: NSRect(x: 0, y: 0, width: 800, height: 525),
                                    styleMask: [.titled], backing: .buffered, defer: false))
        parser.locale = Locale(identifier: "en_US_POSIX")
        parser.dateFormat = "yyyy-MM-dd"
        dateLabel.locale = ImporterLocalization.language.locale
        dateLabel.dateStyle = .long
        build(card: card)
    }

    required init?(coder: NSCoder) { nil }

    private func build(card: CardConfirmation) {
        guard let window else { return }
        window.title = card.kind == "folder" ? L("Scegli le foto dalla cartella") : L("Scegli le foto dalla scheda SD")
        let heading = NSTextField(labelWithString: window.title)
        heading.font = .systemFont(ofSize: 21, weight: .semibold)
        let source = NSTextField(labelWithString: "\(card.name) · \(card.items.count) ORF")
        source.font = .systemFont(ofSize: 13)
        source.textColor = .secondaryLabelColor
        summary.font = .monospacedDigitSystemFont(ofSize: 13, weight: .medium)

        let split = NSView()
        split.setContentHuggingPriority(.init(1), for: .horizontal)
        all.target = self
        all.action = #selector(selectAllPhotos)
        none.target = self
        none.action = #selector(clearAllPhotos)
        let zoom = NSSlider(value: 138, minValue: 94, maxValue: 222, target: self,
                            action: #selector(resizeThumbnails(_:)))
        zoom.setAccessibilityLabel(L("Dimensione delle miniature"))
        zoom.toolTip = L("Dimensione delle miniature")
        zoom.isContinuous = true
        zoom.widthAnchor.constraint(equalToConstant: 92).isActive = true
        let small = NSImageView(image: NSImage(systemSymbolName: "photo", accessibilityDescription: nil) ?? NSImage())
        let large = NSImageView(image: NSImage(systemSymbolName: "photo.fill", accessibilityDescription: nil) ?? NSImage())
        small.symbolConfiguration = .init(pointSize: 10, weight: .medium)
        large.symbolConfiguration = .init(pointSize: 15, weight: .medium)
        let bar = NSStackView(views: [summary, all, none, split, small, zoom, large])
        bar.alignment = .centerY
        bar.spacing = 8

        layout.itemSize = NSSize(width: 138, height: 138)
        layout.minimumInteritemSpacing = 9
        layout.minimumLineSpacing = 9
        layout.headerReferenceSize = NSSize(width: 1, height: 38)
        layout.sectionInset = NSEdgeInsets(top: 0, left: 8, bottom: 10, right: 8)
        layout.sectionHeadersPinToVisibleBounds = true
        gallery.frame = NSRect(x: 0, y: 0, width: 753, height: 350)
        gallery.autoresizingMask = [.width]
        gallery.collectionViewLayout = layout
        gallery.backgroundColors = [.windowBackgroundColor]
        gallery.isSelectable = false
        gallery.dataSource = self
        gallery.delegate = self
        gallery.register(SDPhotoItem.self, forItemWithIdentifier: Self.cellID)
        gallery.register(SDDateHeader.self, forSupplementaryViewOfKind: NSCollectionView.elementKindSectionHeader,
                         withIdentifier: Self.dateID)

        let scroll = NSScrollView()
        scroll.borderType = .bezelBorder
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.documentView = gallery
        let cancel = NSButton(title: L("Annulla"), target: self, action: #selector(cancelSheet))
        cancel.keyEquivalent = "\u{1b}"
        next.target = self
        next.action = #selector(continueSheet)
        next.keyEquivalent = "\r"
        let note = NSTextField(labelWithString: L("Data del file quando manca la data di scatto."))
        note.font = .systemFont(ofSize: 11)
        note.textColor = .secondaryLabelColor
        let footerSpacer = NSView()
        footerSpacer.setContentHuggingPriority(.init(1), for: .horizontal)
        let footer = NSStackView(views: [note, footerSpacer, cancel, next])
        footer.alignment = .centerY
        footer.spacing = 8

        let content = NSStackView(views: [heading, source, bar, scroll, footer])
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 10
        content.translatesAutoresizingMaskIntoConstraints = false
        let wrapper = NSView()
        wrapper.wantsLayer = true
        wrapper.layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
        wrapper.addSubview(content)
        window.contentView = wrapper
        NSLayoutConstraint.activate([
            content.topAnchor.constraint(equalTo: wrapper.topAnchor, constant: 18),
            content.bottomAnchor.constraint(equalTo: wrapper.bottomAnchor, constant: -16),
            content.leadingAnchor.constraint(equalTo: wrapper.leadingAnchor, constant: 20),
            content.trailingAnchor.constraint(equalTo: wrapper.trailingAnchor, constant: -20),
            bar.widthAnchor.constraint(equalTo: content.widthAnchor),
            scroll.widthAnchor.constraint(equalTo: content.widthAnchor),
            scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 300),
            footer.widthAnchor.constraint(equalTo: content.widthAnchor),
        ])
        updateSelection()
    }

    func numberOfSections(in collectionView: NSCollectionView) -> Int { selection.groups.count }

    func collectionView(_ collectionView: NSCollectionView, numberOfItemsInSection section: Int) -> Int {
        selection.groups[section].count
    }

    func collectionView(_ collectionView: NSCollectionView, itemForRepresentedObjectAt path: IndexPath)
        -> NSCollectionViewItem {
        let item = collectionView.makeItem(withIdentifier: Self.cellID, for: path) as! SDPhotoItem
        let photo = selection.groups[path.section][path.item]
        item.configure(photo, checked: selection.chosen.contains(photo.id), loader: loader)
        item.onToggle = { [weak self] id in
            self?.selection.toggle(id)
            self?.updateSelection()
        }
        return item
    }

    func collectionView(_ collectionView: NSCollectionView, didEndDisplaying item: NSCollectionViewItem,
                        forRepresentedObjectAt indexPath: IndexPath) {
        (item as? SDPhotoItem)?.stopThumbnail()
    }

    func collectionView(_ collectionView: NSCollectionView, viewForSupplementaryElementOfKind kind: String,
                        at path: IndexPath) -> NSView {
        let header = collectionView.makeSupplementaryView(ofKind: kind, withIdentifier: Self.dateID,
                                                          for: path) as! SDDateHeader
        header.section = path.section
        header.onToggle = { [weak self] section in
            self?.selection.toggleDate(section)
            self?.updateSelection()
        }
        headers.add(header)
        update(header, section: path.section)
        return header
    }

    private func update(_ header: SDDateHeader, section: Int) {
        let day = selection.dates[section]
        let label = parser.date(from: day).map(dateLabel.string(from:)) ?? day
        header.update(day: label, selected: selection.count(in: section),
                      total: selection.groups[section].count)
    }

    private func updateSelection() {
        summary.stringValue = L("%@ di %@ selezionate", String(selection.chosen.count), String(selection.all.count))
        all.isEnabled = selection.chosen != selection.all
        none.isEnabled = !selection.chosen.isEmpty
        next.isEnabled = !selection.chosen.isEmpty
        for item in gallery.visibleItems() {
            if let cell = item as? SDPhotoItem, let id = cell.photoID {
                cell.setChecked(selection.chosen.contains(id))
            }
        }
        for header in headers.allObjects {
            if let section = header.section {
                update(header, section: section)
            }
        }
    }

    func stopThumbnails() {
        loader.work.cancelAllOperations()
    }

    @objc private func resizeThumbnails(_ sender: NSSlider) {
        let width = CGFloat(sender.doubleValue.rounded())
        layout.itemSize = NSSize(width: width, height: (width * 0.65).rounded() + 48)
        layout.invalidateLayout()
    }

    @objc private func selectAllPhotos() {
        selection.setAll(true)
        updateSelection()
    }

    @objc private func clearAllPhotos() {
        selection.setAll(false)
        updateSelection()
    }

    @objc private func cancelSheet() {
        closeSheet(.cancel)
    }

    @objc private func continueSheet() {
        guard !selection.chosen.isEmpty else { return }
        result = selection.chosen.sorted()
        closeSheet(.OK)
    }

    private func closeSheet(_ response: NSApplication.ModalResponse) {
        guard let window, let parent = window.sheetParent else { return }
        stopThumbnails()
        parent.endSheet(window, returnCode: response)
    }
}
