# TVCast

Piccola app per **Windows** che trasmette lo schermo del PC (tutto, una parte o una singola finestra)
**con l'audio** a una o più Smart TV in rete, via **DLNA/UPnP**. Resta nella barra delle applicazioni
e si può comandare anche dal telefono.

<p align="center">
  <img src="docs/app.png" width="420" alt="Finestra principale di TVCast">
  &nbsp;&nbsp;
  <img src="docs/remote.png" width="300" alt="Telecomando dal telefono">
  &nbsp;&nbsp;
  <img src="docs/links.png" width="300" alt="Elenco dei link della pagina sul telefono">
</p>

---

## Prima di tutto: cosa aspettarsi (onestamente)

- **È un progetto personale nato in una serata**, scritto con l'aiuto di un assistente AI (Claude).
  Funziona per l'uso per cui è nato, ma **non è un prodotto rifinito**: niente test automatici,
  niente installer, pochissime prove su configurazioni diverse.
- **Provato solo su**: un PC Windows 11 con grafica Intel (encoder Quick Sync), e due TV Samsung:
  UE55MU6400 (2017) e The Frame QE43LS03A (2021).
  Usa solo lo standard DLNA/UPnP, quindi *dovrebbe* funzionare anche con TV LG, Sony, Philips,
  Panasonic ecc., **ma non è stato verificato**.
- **C'è un ritardo di circa 2–5 secondi** tra PC e TV. Non dipende da TVCast: il lettore DLNA della
  TV accumula qualche secondo di video prima di partire e non si può configurare.
  Va benissimo per film, partite e video; **non va bene per giochi o per usare il PC guardando la TV**.
- Con il firewall di Windows attivo **non è stato provato**: vedi [Firewall](#firewall).
- Abbiamo provato anche una modalità a bassa latenza (WebRTC, video nel browser della TV) e l'abbiamo
  **abbandonata**: il browser delle TV Samsung decodifica il video in software e non regge più di
  ~25 fotogrammi al secondo, con il risultato di un video a scatti. Il DLNA usa invece il chip video
  della TV ed è fluido.

## Cosa fa

- **Sorgenti**: schermo intero (scelta del monitor), un'area disegnata col mouse, oppure una
  **singola finestra**, anche ritagliata su una parte (es. il player di una pagina web).
  La finestra può essere spostata e **parzialmente coperta**; vedi sotto per i limiti con Chrome.
- **Audio** del PC incluso (quello che senti dalle casse), attivabile/disattivabile.
- **Più TV insieme**: spunti una o più TV; il PC cattura e codifica una volta sola.
  Le TV non sono perfettamente sincronizzate tra loro (ognuna ha il suo buffer).
- **Ricerca automatica** delle TV a intervalli, con **scelta della scheda di rete** (utile se il PC ha
  VPN, macchine virtuali, più schede…).
- **Icona nella barra** che cambia colore (grigio pronto, arancione in attesa, verde in onda, rosso
  errore), menu rapido, notifiche, avvio automatico con Windows.
- **Telecomando dal telefono**: inquadri un QR code e sul telefono vedi un'anteprima della finestra
  trasmessa; **tocchi un punto e il PC ci clicca**. Ci sono anche play/pausa, avanti/indietro,
  scorrimento, ricarica, volume, una barra per gli indirizzi e il pulsante
  "Sulla TV: solo player / pagina intera" per navigare e poi tornare al video.
- **Link della pagina sul telefono**: l'elenco di tutti i link della pagina trasmessa (anche quelli
  fuori vista), con ricerca; tocchi un link e il browser lo apre, senza scrollare né mirare.
- Encoder hardware se disponibile (NVIDIA NVENC, Intel Quick Sync, AMD AMF), altrimenti x264.

## Requisiti

- **Windows 10 (versione 1903 o successiva) o Windows 11.**
- **Python 3.10 o successivo** (provato con 3.11).
- **FFmpeg 8 o successivo** (provato con 9.1). Serve una versione recente perché la cattura di una
  singola finestra usa il filtro `gfxcapture`.
- TV e PC sulla **stessa rete**. Per il telecomando, anche il telefono.

## Installazione passo per passo

### 1. Installa Python

Scaricalo da [python.org](https://www.python.org/downloads/windows/) e durante l'installazione
**spunta "Add python.exe to PATH"**. In alternativa, da un terminale:

```powershell
winget install Python.Python.3.12
```

Controlla che funzioni aprendo un **nuovo** terminale (PowerShell) e scrivendo:

```powershell
python --version
```

### 2. Installa FFmpeg

```powershell
winget install Gyan.FFmpeg
```

Non serve aggiungerlo al PATH: TVCast lo trova da solo nella cartella in cui lo installa winget.
Se lo installi in altro modo, basta che `ffmpeg` sia nel PATH oppure che `ffmpeg.exe` sia nella
cartella di TVCast.

### 3. Scarica TVCast

Con git:

```powershell
git clone https://github.com/manuxio/tvcast.git
cd tvcast
```

oppure scarica lo ZIP dal pulsante verde **Code → Download ZIP** ed estrailo.

### 4. Installa le librerie Python

Consigliato: un ambiente virtuale dentro la cartella, così non tocchi il resto del tuo Python.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

### 5. Avvia

```powershell
.venv\Scripts\pythonw TVCast.pyw
```

(`pythonw` avvia l'app senza la finestra nera del terminale.) Puoi anche creare un collegamento sul
desktop a quel comando. Se non hai usato l'ambiente virtuale, basta un doppio clic su `TVCast.pyw`.

> L'opzione **"Avvia con Windows"** registra l'app con lo stesso Python con cui l'hai avviata
> (quindi quello dell'ambiente virtuale, se usi il comando sopra).

### 6. Primo utilizzo

1. Accendi la TV. Dopo qualche secondo compare nella lista **TV**.
   Se non compare: in **Rete → Scheda** scegli la scheda collegata alla stessa rete della TV e premi
   **Cerca ora**.
2. **Spunta** la TV (o più TV).
3. Scegli **cosa trasmettere** e premi **Avvia streaming**.
4. **Samsung**: la prima volta la TV chiede il permesso di ricevere contenuti dal PC.
   **Accetta col telecomando entro pochi secondi**, altrimenti la richiesta scade: in quel caso premi
   di nuovo Avvia.
5. Dopo 2–5 secondi l'immagine compare sulla TV.

Chiudendo la finestra l'app resta nella barra delle applicazioni; per uscire: icona → **Esci**.

### Firewall

La TV deve potersi collegare al PC per scaricare lo stream, e il telefono per il telecomando.
Lo sviluppo è stato fatto con il firewall di Windows disattivato, quindi **con il firewall attivo non è
stato provato**. Se la TV accetta il comando ma non parte, o il telefono non apre la pagina, la causa
più probabile è il firewall: alla prima esecuzione Windows di solito chiede se consentire Python sulle
reti; consenti almeno le **reti private**. Porte usate da TVCast:

| Uso | Protocollo | Porta |
|---|---|---|
| Ricerca TV (risposte SSDP) | UDP | porte casuali in uscita, risposte dalla TV |
| Stream verso la TV | TCP | 52000–52099 (la prima libera) |
| Telecomando dal telefono | TCP | 47810 (o la prima libera dopo) |

## Uso

### Cosa trasmettere

- **Schermo intero**: tutto il monitor scelto. Con monitor molto larghi (es. 32:9) sulla TV 16:9
  vedrai delle bande nere: meglio usare un'area o una finestra.
- **Area**: **Scegli area…** mostra un velo scuro; trascina un rettangolo (16:9 di default,
  tieni **Shift** per una forma libera), poi **Invio** o doppio clic. L'area è fissa sullo schermo:
  se sposti la finestra, il video "esce" dall'area.
- **Finestra**: scegli la finestra dall'elenco. Con **✂ Ritaglia sul player…** disegni il rettangolo
  sul video: il ritaglio è relativo alla finestra, quindi resta giusto anche se la sposti.
  La cattura (Windows Graphics Capture) funziona anche con la finestra **parzialmente coperta**, ma:
  - **non** può essere ridotta a icona: Windows smette di disegnarla e non c'è più niente da catturare;
  - **Chrome (e in genere i browser basati su Chromium) smette di disegnare una finestra quando è
    completamente coperta** da altre, per risparmiare energia: sulla TV il video si ferma.
    Nelle nostre prove è successo proprio così. La soluzione nota (**non ancora verificata da noi**)
    è avviare Chrome, dopo averlo chiuso del tutto, con:
    ```
    chrome.exe --disable-features=CalculateNativeWinOcclusion --disable-backgrounding-occluded-windows
    ```
    (si può aggiungere al campo "Destinazione" di un collegamento a Chrome).

### Opzioni

- **Qualità** (4–20 Mbit/s): 8–12 bastano quasi sempre. Se la sorgente è già di bassa qualità
  (es. uno streaming web a 576p) alzare il bitrate non migliora nulla.
- **Fotogrammi**: 50 fps per contenuti europei (TV, calcio), 60 per video/giochi a 60.
  Se vedi oggetti in movimento "sdoppiati" o con aloni, disattiva sulla TV l'interpolazione del moto
  (Samsung: *Impostazioni → Immagine → Impostazioni esperto → Auto Motion Plus → Off*).
- **Risoluzione max**: 1080p o 720p. Ingrandire la sorgente sul PC oltre la sua risoluzione reale
  non aggiunge dettaglio: meglio lasciare che sia la TV a ingrandire.
- Cambiare un'opzione (o le TV spuntate) mentre si trasmette riavvia lo stream da solo.

### Telecomando dal telefono

1. **📱 Mostra QR code** (o dal menu dell'icona) e inquadralo con la fotocamera del telefono.
2. Puoi salvare la pagina tra i preferiti: l'indirizzo resta valido finché non premi **Nuova chiave**.

Cosa sapere:

- Comanda **la finestra trasmessa** (in modalità Area/Schermo intero: la finestra al centro
  dell'inquadratura).
- Clic e tasti sono **simulati**: per funzionare, la finestra viene portata in primo piano sul PC e il
  puntatore del mouse si sposta davvero. Se in quel momento qualcuno sta usando il PC, se ne accorge.
- L'anteprima si aggiorna circa una volta al secondo.
- **🔗 Link della pagina** legge i link tramite l'accessibilità di Windows (UI Automation), la stessa
  usata dai lettori di schermo: niente estensioni da installare. Su una pagina con ~140 link la prima
  lettura richiede circa 1 secondo. Toccando un link, il browser lo apre in background; se il link non
  si lascia "attivare", TVCast ne digita l'indirizzo nella barra del browser.
  Provato in lettura con Chrome; **l'apertura dei link non è ancora stata provata**. Con altri browser
  (Edge, Firefox) dovrebbe funzionare ma non è stato verificato.
- Dopo aver cambiato pagina, il player potrebbe essere in un'altra posizione: usa
  "Sulla TV: pagina intera" e rifai il ritaglio se serve.
- **Sicurezza**: la pagina è protetta solo da una chiave casuale nell'indirizzo e passa in **HTTP non
  cifrato** sulla rete locale. Chi ha l'indirizzo (o intercetta il traffico della rete) può muovere
  mouse e tastiera del PC. Usalo solo su reti di cui ti fidi e disattivalo se non ti serve
  (interruttore **Attivo**).

## Come funziona (per i curiosi)

1. Ricerca TV con **SSDP** (multicast UPnP), inviata da ciascuna scheda di rete.
2. **FFmpeg** cattura lo schermo (`ddagrab`, Desktop Duplication) o la finestra (`gfxcapture`,
   Windows Graphics Capture) e codifica in **H.264** (hardware se possibile) + **AAC**.
   L'audio di sistema arriva da **WASAPI loopback** (`pyaudiowpatch`).
3. Il risultato (MPEG-TS) è servito da un piccolo server HTTP interno.
4. Alla TV si manda il comando UPnP **AVTransport** `SetAVTransportURI` + `Play` con l'indirizzo dello
   stream; TVCast controlla lo stato della TV ogni 2 secondi.

Dettagli che ci sono costati tempo, se vuoi riusare il codice:

- Le TV si collegano a stream già avviato: servono **SPS/PPS ripetuti a ogni keyframe**
  (`-bsf:v dump_extra`), altrimenti con alcuni encoder hardware la TV non decodifica nulla.
- Su Windows con Hyper-V/WSL alcune porte (es. 8090) sono **riservate**: il bind fallisce con
  `WinError 10013`.
- Se non suona nulla, il loopback WASAPI **non produce dati** e FFmpeg si blocca in attesa
  dell'audio: TVCast inserisce silenzio a ritmo costante.

## File e dati

| Percorso | Contenuto |
|---|---|
| `TVCast.pyw` | avvio dell'app |
| `tvcast/core.py` | ricerca TV, controllo UPnP, FFmpeg, server dello stream |
| `tvcast/app.py` | interfaccia e icona nella barra |
| `tvcast/remote.py` | telecomando dal telefono |
| `tvcast/links.py` | lettura e apertura dei link della pagina (UI Automation) |
| `tvcast/picker.py` | selezione dell'area |
| `tvcast/winutil.py` | funzioni Windows (monitor, finestre, cattura, input simulato) |
| `%APPDATA%\TVCast\config.json` | impostazioni (compresa la chiave del telecomando) |
| `%APPDATA%\TVCast\tvcast.log` | registro, utile se qualcosa non va |

## Limiti noti

- Solo Windows.
- Ritardo di 2–5 s (vedi sopra); più TV non sincronizzate tra loro.
- Con più monitor, l'ordine dei monitor è dedotto (principale per primo) e potrebbe non coincidere
  con quello usato da FFmpeg: con un solo monitor non è un problema.
- Le finestre ridotte a icona non si possono catturare; con Chrome nemmeno quelle completamente
  coperte, salvo avviarlo con le opzioni indicate sopra (non verificato).
- Il telecomando simula mouse e tastiera (vedi sopra) e non "capisce" la pagina: clicca dove tocchi.
- L'interfaccia è solo in italiano.

## Licenza

[MIT](LICENSE): puoi usare, modificare e ridistribuire il codice liberamente, mantenendo
l'avviso di copyright. Nessuna garanzia.

## Note

Trasmetti solo contenuti che hai il diritto di guardare. TVCast non è affiliato a Samsung né ad altri
produttori di TV.
