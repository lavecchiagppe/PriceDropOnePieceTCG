# Far girare la raccolta online, a PC spento

La raccolta dei prezzi e l'invio delle notifiche girano sui server di GitHub
(GitHub Actions). Il tuo PC puo stare spento o scollegato: serve solo quando
vuoi guardare la dashboard, che resta locale.

Cosa cambia rispetto a ora:

| | Sul PC | Su GitHub Actions |
|---|---|---|
| Raccolta prezzi | attivita pianificata di Windows | workflow `.github/workflows/raccolta.yml`, una rilevazione ogni 5 minuti, in catena continua |
| Notifiche email e Telegram | si | si, identiche |
| Toast di Windows | si | no: i runner sono Linux, il canale si disattiva da se |
| Storico prezzi | `data/pricedrop.db` locale | cache fra i cicli, artifact a ogni ciclo, branch `dati` una volta al giorno |
| Dashboard | `python -m pricedrop serve` | facoltativa, in sola lettura: vedi "Dashboard online" |

## Perche il repository deve essere pubblico

I minuti di GitHub Actions sono illimitati sui repository pubblici, mentre su
quelli privati il piano gratuito ne da 2000 al mese. Un ciclo ogni 5 minuti
sono fino a 8600 rilevazioni al mese, e il job resta acceso mentre aspetta fra
una e l'altra: su un repository privato la quota finirebbe in un paio di
giorni.

Pubblico significa che **il codice** e **lo storico dei prezzi** sono visibili a
chiunque. I segreti no: token CardTrader, password SMTP e credenziali Telegram
vivono nei Secrets del repository, che non compaiono ne nel codice ne nei log.
Il file `.env` resta escluso da git (`.gitignore`).

Se un domani preferisci il repository privato, basta alzare l'intervallo nel
cron del workflow: `0 * * * *` (ogni ora) sta comodamente nella quota.

## Ogni quanto, e perche il job si da la frequenza da solo

Le rilevazioni sono una ogni 5 minuti, ma **non** e il cron a scandirle.

La prima versione usava `cron: */5`, il minimo consentito da GitHub. Non ha
funzionato: workflow attivo, cron valido, Actions abilitato, e in cinquanta
minuti nemmeno un run pianificato. Non era un errore di configurazione, e un
comportamento noto: i run `schedule` sono dichiaratamente "best effort",
vengono accodati e sotto carico scartati, e gli intervalli brevi sono i primi
a saltare.

Nemmeno un cron ogni quarto d'ora e bastato: in dodici ore GitHub ne ha
eseguito **uno solo**, su una quarantina di slot. Il cron funziona, ma non e
un orologio.

Quindi la frequenza non dipende piu da lui, ma da due meccanismi:

1. **Dentro al job**, si raccoglie **tre volte a 5 minuti di distanza**. Il
   ciclo singolo sta in `.github/actions/raccogli/action.yml`, richiamato tre
   volte da `raccolta.yml`: raccoglie, consolida il database e ripubblica
   l'artifact. Cosi il PC puo allinearsi gia a meta job, senza aspettare che
   finisca.
2. **Fra un job e l'altro**, l'ultimo step lancia il run successivo. Ogni
   anello dura circa dodici minuti, quindi la catena copre le 24 ore senza
   buchi, e non dipende da nessuno scheduler.

La catena funziona **senza token personali**: la regola per cui un workflow
non puo avviarne un altro col `GITHUB_TOKEN` ha due eccezioni esplicite,
`workflow_dispatch` e `repository_dispatch`. Serve solo `actions: write` nei
permessi del workflow.

Il cron resta, ma col ruolo di rete di sicurezza: se la catena si spezza (un
run cancellato, un guasto di GitHub), al prossimo slot onorato riparte da se.

### Fermare la catena

Questo e l'unico modo di interrompere la raccolta, ed e immediato: crea sul
branch `main` un file vuoto che si chiami

```
.github/ferma-catena
```

Si fa anche dall'interfaccia di GitHub, senza PC: **Add file -> Create new
file**, come nome `.github/ferma-catena`, poi **Commit changes**. L'ultimo
step lo controlla a ogni anello e non rilancia. Il ciclo in corso arriva
comunque in fondo.

Per ripartire: cancella il file e lancia una raccolta da **Actions ->
Raccolta prezzi -> Run workflow**.

C'e anche un freno automatico: se un run fallisse in pochi secondi, la catena
si rilancerebbe a raffica. Lo step aspetta comunque fino a dieci minuti prima
di rilanciare, quindi nemmeno nel caso peggiore si superano i sei run l'ora.

Il vincolo che resta non sono i minuti ma l'API di CardTrader: un ciclo fa una
trentina di chiamate (le espansioni, i listing di ogni set, le riverifiche),
quindi a 5 minuti si arriva nell'ordine delle 9000 chiamate al giorno. Il
provider rallenta da se fra una chiamata e l'altra e gestisce i 429 con attesa
progressiva, ma se un domani CardTrader stringesse i limiti, il posto dove
intervenire e il cron qui sotto.

## Dove vive il database, e perche non su main

Lo storico deve sopravvivere fra un ciclo e l'altro: senza, ogni run
ripartirebbe da zero, la regola di calo nel tempo non si accenderebbe mai e le
stesse segnalazioni verrebbero rimandate in continuazione.

La prima versione di questo progetto lo committava su `main` a ogni ciclo. Era
insostenibile, e vale la pena sapere perche: git non sa fare delta fra due
versioni di un file SQLite, quindi **ogni** commit ristora il file intero, circa
275 KB compressi. A 5 minuti sono 288 commit al giorno, e la cronologia del
repository avrebbe superato in pochi giorni il gigabyte che GitHub consiglia di
non passare.

Ora il file viaggia su tre binari, con ruoli distinti:

| Binario | A cosa serve | Costo |
|---|---|---|
| Cache di Actions | passa il database da un ciclo al successivo | nessuno sulla cronologia git |
| Artifact | riscritto a ogni rilevazione; da qui si allinea il PC | nessuno; su repo pubblico lo spazio e gratuito |
| Branch `dati` | copia durevole se la cache viene sfrattata | un commit al giorno, ~20 MB compressi |

Il branch `dati` tiene **un solo commit**: viene ricreato ogni volta come branch
orfano, perche serve l'ultima copia buona, non la storia di tutti i giorni.

### Quanto dettaglio resta

GitHub rifiuta i file oltre i 100 MB, e il database cresceva di 10 MB al giorno:
a dicembre 2026 il backup e rimasto fermo tre settimane per questo. Ora:

- **La copia e compressa** (`pricedrop.db.gz`), circa un quinto dell'originale.
- **Nel cloud il dettaglio dura 14 giorni.** Dei giorni precedenti resta il
  riassunto giornaliero, e nei grafici un punto al giorno. Prima di togliere una
  rilevazione si controlla che il suo giorno sia riassunto; l'ultimo prezzo di
  ogni carta resta comunque. I giorni si cambiano con `PRICEDROP_PRUNE_DAYS` in
  `raccolta.yml`.
- **Il PC non cancella nulla**: conserva tutto il dettaglio che ha scaricato. Se
  resta spento oltre 14 giorni, dei giorni persi riceve i riassunti.
- **Se il backup fallisce arriva un'email**, al massimo una al giorno.

Per ripristinare una copia a mano, estrai `data/pricedrop.db.gz` dal branch
`dati`: contiene il database, ma non collezione e watchlist, che stanno sul PC.

Conseguenza pratica: su `main` il database non c'e, ed e giusto cosi. La
dashboard locale scrive nello stesso file (collezione, watchlist), e un file
versionato manderebbe in conflitto ogni `git pull`.

## Passi per attivarlo

### 1. Crea il repository su GitHub

Serve un account GitHub (gratuito). Poi, da questa cartella:

```powershell
git init
git add .
git commit -m "Primo commit"
```

Crea il repository vuoto su github.com (pulsante **New**, nome per esempio
`PriceDropOnePieceTCG`, visibilita **Public**, senza README ne .gitignore), poi:

```powershell
git remote add origin https://github.com/TUO-UTENTE/PriceDropOnePieceTCG.git
git branch -M main
git push -u origin main
```

### 2. Imposta i segreti

Nel repository su GitHub: **Settings** -> **Secrets and variables** ->
**Actions** -> **New repository secret**. Vanno creati uno per uno, con questi
nomi esatti (i valori li copi dal tuo `.env` locale):

| Nome del secret | Valore |
|---|---|
| `CARDTRADER_API_TOKEN` | il token JWT della Full API |
| `SMTP_HOST` | `smtp.gmail.com` |
| `SMTP_PORT` | `587` |
| `SMTP_USER` | l'indirizzo con cui ti autentichi |
| `SMTP_PASSWORD` | la password per le app di 16 caratteri |
| `EMAIL_TO` | il destinatario degli alert |
| `TELEGRAM_BOT_TOKEN` | solo se usi Telegram |
| `TELEGRAM_CHAT_ID` | solo se usi Telegram |

I secret che lasci fuori semplicemente disattivano quel canale: il workflow non
si rompe.

### 3. Prova il primo ciclo a mano

Nel repository: tab **Actions** -> workflow **Raccolta prezzi** -> **Run
workflow**. Dopo un paio di minuti controlla il log dello step "Raccogli i
prezzi e invia le notifiche": deve stampare quante espansioni ha letto e quante
segnalazioni ha prodotto. Se c'erano segnalazioni nuove, l'email arriva.

Dal ciclo successivo parte da se, ogni 15 minuti.

### 4. Spegni la raccolta locale

Non e opzionale: se la lasci attiva, il PC e GitHub raccolgono entrambi, le
chiamate all'API raddoppiano e i due database divergono, perche ognuno scrive
snapshot che l'altro non ha. Va rimossa **solo** l'attivita di raccolta:

```powershell
Unregister-ScheduledTask -TaskName 'PriceDropOnePieceTCG-Raccolta' -Confirm:$false
```

Non usare `scripts\disinstalla-autostart.ps1` per questo: rimuove anche l'avvio
automatico della dashboard e il collegamento sul desktop, che in locale
restano utili.

## Tenere allineata la dashboard locale

Non serve fare nulla a mano: la dashboard si allinea da se'.

- **A ogni visita.** Aprire una pagina avvia un allineamento in sottofondo. La
  pagina non aspetta, quindi i dati appena scaricati si vedono al clic
  successivo: scaricare l'artifact prima di rispondere aggiungerebbe qualche
  secondo a ogni clic. Un intervallo minimo interno, pari al ciclo di raccolta,
  evita un download per ogni clic di navigazione.
- **Col pulsante "Aggiorna dal cloud"**, in alto a destra. Questo invece
  aspetta: al ricaricamento della pagina i dati nuovi sono gia' dentro.
- **Da riga di comando**, utile per vedere cosa ha portato:

```powershell
python -m pricedrop sync
```

In fondo a ogni pagina c'e' lo stato: quando e' avvenuto l'ultimo allineamento,
quanti snapshot ha portato, e l'eventuale motivo di un fallimento.

### Come funziona

Il sync scarica l'artifact piu' recente tramite la CLI `gh`, che sul PC e' gia'
autenticata: nessun token da incollare da qualche parte. Guarda l'elenco degli
artifact, non quello dei run conclusi: il workflow ne ripubblica uno a ogni
rilevazione, quindi le rilevazioni intermedie sono scaricabili mentre il job e'
ancora in corso. Poi
**travasa** nel database locale le righe che mancano, riconoscendole dalla loro
chiave naturale (per gli snapshot la coppia carta + istante, per le
segnalazioni il fingerprint). Non sovrascrive il file e non cancella niente.

Questo e' il punto importante: **collezione e watchlist esistono solo in
locale**, perche le compili dalla dashboard e il cloud non le tocca mai.
Prendere il file remoto come verita' le avrebbe cancellate a ogni sync. Per lo
stesso motivo, un ciclo lanciato a mano con "Raccogli ora" non va perso.

Se `gh` non e' installato o non e' autenticato, il pulsante non compare
nemmeno, e il resto della dashboard funziona come sempre sui dati che il PC ha
gia'.

## La watchlist va dal PC al cloud: `seguite.json`

Il sync porta i dati solo dal cloud al PC, quindi la raccolta nel cloud non
vedrebbe mai la watchlist locale. Serve soprattutto per le carte di espansioni
non monitorate, che senza questo non riceverebbero mai un prezzo.

Il ponte e' il file `seguite.json` sul branch `main`: a ogni "Segui" o "Togli"
la dashboard lo riscrive tramite l'API di GitHub (`gh`, gia' autenticato),
creando un piccolo commit. Il workflow fa checkout di `main` a ogni anello della
catena, quindi le carte nuove vengono raccolte dall'anello successivo, entro
un quarto d'ora circa.

- Il file viene scritto solo su GitHub, mai nella cartella locale: per averlo
  anche qui basta un `git pull`, senza conflitti.
- Lo stato dell'ultimo invio, e un pulsante "Invia ora" per riprovare, stanno
  in cima alla pagina Watchlist.
- Il commit non lancia nessun workflow: `raccolta.yml` non reagisce ai push.

## Cose da sapere

- **Il cron di GitHub e "best effort".** Nelle ore di punta un ciclo puo partire
  con qualche minuto di ritardo o essere saltato. Per un monitoraggio prezzi non
  cambia nulla, ma non e un orologio svizzero.
- **I workflow pianificati si sospendono dopo 60 giorni di inattivita del
  repository.** Qui non succede: il commit giornaliero sul branch `dati` conta
  come attivita.
- **Se la cache viene sfrattata** (succede dopo 7 giorni senza accessi, o oltre
  i 10 GB di cache per repository) il workflow riparte dal branch `dati`,
  perdendo al massimo i cicli della giornata in corso. Con un ciclo ogni 5
  minuti la cache viene letta e riscritta in continuazione, quindi e' uno
  scenario raro.
- **Il repository non cresce piu' in modo preoccupante**: un commit al giorno su
  un branch che tiene un solo commit.

## Dashboard online

Una copia della dashboard in sola lettura, raggiungibile da un indirizzo https.
Gira sul piano gratuito di [Render](https://render.com): non raccoglie prezzi e
non manda avvisi, legge la copia del database che il workflow pubblica a ogni
ciclo nella release `dati-online`.

### Pubblicarla

1. Controlla che nella pagina **Releases** del repository ci sia `dati-online`
   con il file `pricedrop.db.gz`: compare dopo il primo ciclo di raccolta.
2. Crea un account su Render. Se chiede una carta di pagamento, fermati.
3. Scegli **New > Blueprint** e indica questo repository. Render legge
   `render.yaml` e propone il servizio `pricedrop`, piano **Free**.
4. Alla voce `PRICEDROP_PASSWORD` inserisci una password lunga, almeno 16
   caratteri, che non usi altrove. Non scriverla nel repository, che e'
   pubblico.
5. Conferma e aspetta la fine della pubblicazione. L'indirizzo compare in alto
   nella pagina del servizio. L'utente e' `pricedrop`.

Su Render non serve nessun'altra chiave: ne' CardTrader, ne' email, ne' GitHub.

### Cosa aspettarsi

- Dopo 15 minuti senza visite il sito si addormenta. La prima apertura dopo
  richiede circa un minuto, piu' il caricamento dei prezzi: la pagina di attesa
  si aggiorna da sola.
- I prezzi hanno al massimo circa mezz'ora. Se l'ultima rilevazione supera
  un'ora, in cima a ogni pagina compare un avviso.
- La collezione non c'e': il repository e' pubblico, e pubblicarla mostrerebbe
  a chiunque quantita' e prezzi d'acquisto. La password protegge il sito, non
  lo storico dei prezzi e le carte seguite, gia' visibili nel repository.

### Aggiornarla

I dati si aggiornano da soli. Il codice nuovo no: su Render, **Manual Deploy >
Deploy latest commit**. Per cambiare password, modifica `PRICEDROP_PASSWORD`
nella pagina **Environment**.

### Spegnerla

Elimina o sospendi il servizio su Render. Per smettere anche di pubblicare la
copia dei dati, togli dal workflow il passo "Pubblica la copia per la dashboard
online" ed elimina la release `dati-online`.
