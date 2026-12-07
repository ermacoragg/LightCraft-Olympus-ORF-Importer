# LightCraft Importer

LightCraft Importer is an independent macOS companion for LightCraft. It lets you select Olympus and OM System ORF photos from an SD card or folder, converts them to lossless DNG using Adobe DNG Converter, and imports them into a LightCraft library. The workflow was tested with an OM System OM-1.

## Requirements

The universal build supports Apple silicon and Intel Macs running macOS 14 or later.

| Dependency | Use |
| --- | --- |
| Adobe DNG Converter | Converts ORF files to lossless DNG. Install it in `/Applications`. |
| LightCraft | Imports the DNG files into the local library through Control Mode. Install it in `/Applications`. The reference version is 0.22.0. |
| Python 3.10 or later | Runs the import pipeline using the standard library. The app detects python.org and Homebrew installations in their standard locations. |

When you choose an import source or set up monitoring, the app checks these dependencies. If any are missing, it offers the official download links and lets you check again. The DMG requires only the three dependencies above. Building from source also requires the Xcode Command Line Tools.

[LightCraft](https://github.com/storytold/lightcraft) · [Adobe DNG Converter](https://helpx.adobe.com/camera-raw/desktop/dng-and-file-formats/adobe-dng-converter.html) · [Python for macOS](https://www.python.org/downloads/macos/)

## Installation and first launch

1. Download the DMG from the [release page](https://github.com/ermacoragg/LightCraft-Olympus-ORF-Importer/releases/latest) and compare its SHA-256 hash with `SHA256SUMS.txt`.
2. Open the DMG, drag LightCraft Importer into **Applications**, and try opening it from there.
3. The app is ad hoc signed and has no Apple notarization. If macOS blocks the first launch, go to **System Settings → Privacy & Security**, find the LightCraft Importer notice under **Security**, click **Open Anyway**, and confirm.
4. Choose English, Italian, French, or German in the first-launch language dialog.

[Apple Support](https://support.apple.com/en-us/102445)

## Import photos

1. Open LightCraft and select the destination library.
2. In LightCraft Importer, choose **SD card** or **Choose a folder**.
3. Select the photos in the preview grid, click **Continue**, and choose how to handle duplicates. Choose **Import only new photos** for your first import.

The importer reads the selected SD card or folder and preserves its originals. It archives verified working copies of the ORFs under `~/Pictures/LightCraft/IMPORTED` and stores the DNG files in the LightCraft library’s `Originals` folder. New SD card imports organize both the DNG files and the archived ORFs as `YYYY/YYYY-MM-DD` by capture date. If the photo has no EXIF capture date, the importer uses the file date shown in the preview. If you choose to replace a verified match, the importer saves the previous DNG in the library’s `Import Backups` folder.

To monitor a folder and SD card mounts, choose **Set up and install** and specify the folder and SD card mount point. Use **Configure monitoring** to change these settings later. You can also import manually at any time.

The **LightCraft Importer** menu includes **About LightCraft Importer**, with links to the license and repository, **Language**, and **Quit LightCraft Importer** (⌘Q). Logs are in `~/Pictures/LightCraft/Logs`.

## License

The LightCraft Importer license permits use in professional work and free redistribution under its terms. It prohibits selling the software and derivative versions. LightCraft and Adobe DNG Converter are subject to their own terms. [License](LICENSE)

## Build and test

With macOS, the Xcode Command Line Tools, and Python 3.10 or later, run these commands from the repository root.

```sh
python3 -m unittest discover -s Script/sources -p 'test_*.py'
python3 Script/sources/build_release.py
```

The build writes the app and DMG to `Distribuzione/` and uses ad hoc signing by default.

The app icon is `Script/sources/LightCraft.icns`. To regenerate it, compile `IconBuild.swift` with `ImporterIcon.swift`, run the program with an empty `.iconset` folder as its output, and convert the folder with `iconutil -c icns`.
