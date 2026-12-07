# LightCraft Importer

LightCraft Importer è un’app indipendente per macOS. Seleziona gli ORF di una scheda SD o di una cartella, li converte in DNG lossless con Adobe DNG Converter e li importa nella libreria LightCraft. Il flusso è stato provato con OM System OM-1.

## Installazione

Servono macOS 14 o successivo e tre dipendenze installate separatamente. La build include eseguibili Apple Silicon e Intel.

| Dipendenza | A cosa serve |
| --- | --- |
| Adobe DNG Converter | Converte gli ORF in DNG lossless. Installalo in `/Applications`. |
| LightCraft | Riceve i DNG nella libreria locale tramite Control Mode. Installalo in `/Applications`. La versione di riferimento è 0.22.0. |
| Python 3.10 o successivo | Esegue la pipeline usando la libreria standard. L’app riconosce le installazioni da python.org e Homebrew nei loro percorsi standard. |

Il primo avvio mostra lo stato dei tre componenti. Se ne manca uno, l’app offre il link ufficiale e consente di ripetere la verifica prima di proseguire. Lightroom, Photoshop, pacchetti pip e strumenti di sviluppo sono superflui per usare il DMG. Xcode Command Line Tools servono per compilare.

1. Apri LightCraft e seleziona la libreria di destinazione.
2. Apri il DMG, trascina LightCraft Importer in Applicazioni e avvialo da lì.
3. Scegli la lingua. Puoi usare subito l’importazione manuale oppure selezionare **Configura e installa** per attivare il monitor di una cartella e delle schede SD.
4. Scegli **Scheda SD** o **Scegli una cartella**, seleziona le foto e premi **Continua**. Per la prima prova usa **Importa solo i nuovi**.

La scheda e la cartella selezionata vengono lette senza spostarne gli originali. Le copie di lavoro verificate degli ORF finiscono in `~/Pictures/LightCraft/IMPORTED`, mentre i DNG sono nella cartella `Originals` della libreria. L’opzione di sostituzione aggiorna il DNG di una corrispondenza verificata e conserva il DNG precedente in `Import Backups` nella libreria.

Per cambiare cartella o scheda seleziona **Configura il watcher**. La lingua si può scegliere al primo avvio oppure dal menu **LightCraft Importer → Lingua**. Il menu contiene anche **Informazioni**, con versione, licenza e repository, ed **Esci** (⌘Q). I log sono in `~/Pictures/LightCraft/Logs`. Nel DMG trovi anche la guida in italiano, inglese, francese e tedesco.

[LightCraft](https://github.com/storytold/lightcraft) · [Adobe DNG Converter](https://helpx.adobe.com/camera-raw/desktop/dng-and-file-formats/adobe-dng-converter.html) · [Python per macOS](https://www.python.org/downloads/macos/)

### Primo avvio e Gatekeeper

Il [DMG della release 5.6.0](https://github.com/ermacoragg/LightCraft-Olympus-ORF-Importer/releases/tag/v5.6.0) ha una firma ad hoc, senza notarizzazione Apple. Scaricalo dalla pagina ufficiale della release e confronta lo SHA-256 con quello pubblicato.

1. Trascina l’app in **Applicazioni** e prova ad aprirla da lì.
2. Se macOS blocca l’avvio, apri **Impostazioni di Sistema → Privacy e sicurezza**. Nella sezione **Sicurezza**, fai clic su **Apri comunque** accanto all’avviso per LightCraft Importer.
3. Conferma l’apertura. macOS salva l’eccezione per questa app.

[Guida Apple](https://support.apple.com/it-it/102445)

## Licenza

La [licenza di LightCraft Importer](LICENSE) consente l’uso anche per attività professionali e la redistribuzione gratuita alle condizioni indicate. Vieta la vendita del software e delle versioni derivate. LightCraft e Adobe DNG Converter restano soggetti alle rispettive condizioni.

## Build e test

Su macOS con gli strumenti a riga di comando di Xcode e Python 3.10 o successivo, dalla radice del progetto esegui:

```sh
python3 -m unittest discover -s Script/sources -p 'test_*.py'
python3 Script/sources/build_release.py
```

Il risultato è in `Distribuzione/`. La build predefinita usa la firma ad hoc, come la release GitHub.

L’icona del bundle è `Script/sources/LightCraft.icns`. Per aggiornarla, compila `IconBuild.swift` insieme a `ImporterIcon.swift`, esegui il programma su una cartella vuota con estensione `.iconset` e converti la cartella con `iconutil -c icns`.

## English

LightCraft Importer is an independent macOS companion for LightCraft. It converts selected Olympus and OM System ORF files to lossless DNG using Adobe DNG Converter and imports them into the LightCraft library. The workflow was tested with an OM System OM-1. Install Python 3.10 or later, LightCraft and Adobe DNG Converter first. See the quick-start guide in Italian, English, French and German inside the DMG for setup and import steps.

If macOS blocks the first launch, go to **System Settings → Privacy & Security → Open Anyway** and confirm. First try opening the copy in **Applications** so macOS shows the option. [Apple Support](https://support.apple.com/en-us/102445)
