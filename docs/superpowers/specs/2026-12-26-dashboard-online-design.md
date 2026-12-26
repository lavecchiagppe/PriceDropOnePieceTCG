# Dashboard online, in sola lettura

Data: 2026-12-26. Stato: approvato; costruito, la prova su Render è da fare.

## Perché

La dashboard si apre solo dal PC di casa. La si vuole consultare da un
indirizzo web, anche dal telefono e a PC spento, senza pagare un hosting.

## Obiettivi

- Un indirizzo https con dashboard, watchlist, pagina della carta, mercato e
  ricerca.
- Prezzi vecchi al massimo di circa mezz'ora quando la catena di raccolta gira.
- Costo zero, senza inserire una carta di pagamento se Render non la chiede.
- La dashboard sul PC, la raccolta e gli avvisi restano come sono.

## Fuori dal progetto

- Modifiche da online: watchlist, soglie e collezione si cambiano dal PC.
- La collezione. Il repository è **pubblico**, quindi pubblicare la copia
  usata dal sito renderebbe visibili quantità e prezzi d'acquisto.
- Più utenti, notifiche dal sito, dominio personale.
- Rifacimento grafico per il telefono: si correggono solo i punti illeggibili.

## Cosa non deve succedere

- Il sito online non raccoglie prezzi, non manda avvisi e non scrive su GitHub.
- Nessun segreto (CardTrader, email, Telegram, GitHub) arriva su Render.
- Se la pubblicazione dei dati fallisce, raccolta, avvisi e backup proseguono.
- Senza password configurata il sito non si apre: non diventa mai pubblico per
  una dimenticanza.

## Strade considerate

| Strada | Pro | Contro |
|---|---|---|
| **App su Render gratuito (scelta)** | Riusa le pagine che ci sono | Si addormenta dopo 15 minuti, processore molto limitato |
| Server gratuito su Google Cloud | Sempre acceso, disco permanente | Un server da configurare e aggiornare, rischio di costi oltre soglia |
| Pagine statiche su GitHub Pages | Veloci, nessun risveglio, nessun account nuovo | Niente password; ricerca e filtri da riscrivere |

Se la prova su Render non supera i criteri in fondo, si torna a scegliere fra
le altre due.

## Come arrivano i dati

1. A fine ciclo, dopo l'alleggerimento, il workflow comprime il database e lo
   carica come file di una *release* fissa chiamata `dati-online`, sostituendo
   il precedente. Il passo ha `continue-on-error`: non può fermare il resto.
2. Il sito scarica quel file all'avvio. Poi, a ogni visita, se la copia ha più
   di 10 minuti ne cerca una nuova in un thread, senza far attendere la pagina.
3. Scarica anche `seguite.json` da `main` e ne ricava la watchlist con le
   soglie, perché nel database del cloud la watchlist è vuota.

La release si scarica senza credenziali. L'artifact usato dal PC richiederebbe
un token GitHub su Render; il branch `dati` è fermo a una copia al giorno. Non
si espone nulla di nuovo: database e carte seguite sono già pubblici.

`seguite.json` contiene anche le carte solo possedute, oggi indistinguibili da
quelle possedute e anche seguite. La dashboard locale aggiunge
`"solo_posseduta": true` a quelle fuori dalla watchlist, e il sito le salta.
Chi legge già il file ignora la chiave.

**Sostituzione della copia.** Ogni scaricamento finisce in un file nuovo. Solo
dopo decompressione riuscita (il gzip ha un suo controllo) e una lettura di
prova il sito passa al file nuovo; quello vecchio si cancella allo scaricamento
seguente, così una pagina in corso non resta senza dati. Se qualcosa va storto
resta la copia precedente, con l'errore a fondo pagina.

## Modalità online

Si accende con `PRICEDROP_ONLINE=1`. Senza, l'app si comporta come oggi.

- **Accesso:** utente e password del browser (HTTP Basic) su tutte le pagine
  tranne `/health`. Utente `pricedrop`, password in `PRICEDROP_PASSWORD`, almeno
  16 caratteri; se manca o è più corta l'app non parte. Confronto a tempo
  costante. La password la sceglie e la inserisce l'utente su Render.
- **Sola lettura:** ogni richiesta diversa da GET o HEAD riceve 405, qualunque
  sia la pagina. Spariscono pulsanti e moduli di modifica, «Raccogli ora»,
  «Aggiorna dal cloud» e la voce Collezione; `/collection` risponde 404.
- **Niente attività proprie:** scheduler, sync con `gh`, pubblicazione della
  watchlist e chiamate a CardTrader sono spenti. Nella ricerca, un set mai
  sfogliato mostra «non disponibile online» invece di scaricarlo.
- **Primo avvio:** il server risponde subito. Finché i dati non ci sono, mostra
  «Sto caricando i prezzi» e si ricarica da solo; dopo un errore di
  scaricamento riprova e dice il motivo.
- **Età dei dati:** ogni pagina mostra l'ora dell'ultima rilevazione. Oltre
  un'ora compare un avviso ben visibile.
- **Ora italiana:** `TZ=Europe/Rome`, altrimenti il server mostrerebbe UTC.

## Pubblicazione su Render

- `render.yaml` nel repository: piano gratuito, Francoforte, `/health` come
  controllo, Python 3.12, avvio su `0.0.0.0` e porta `PORT`.
- Aggiornamento automatico spento: ogni modifica alla watchlist fa un commit su
  `main` e ripubblicherebbe il sito senza motivo. Il codice nuovo si pubblica
  con un clic. I dati si aggiornano comunque da soli.
- L'account lo crea l'utente e la password la inserisce lui. Le istruzioni
  stanno in `CLOUD.md`.

## Misure di partenza

Su una copia dei dati veri alleggerita a 14 giorni, sul PC:

- database 117 MB, 26 MB compresso;
- memoria dell'app: picco 73 MB, contro i 512 MB di Render;
- processore per pagina: 0,02-0,22 s, watchlist 0,55 s.

Render dà un decimo di processore. Come stima, moltiplicando per dieci, quasi
tutte le pagine starebbero entro 2 secondi e la watchlist sui 6. Il processore
di Render può essere più lento di quello del PC: decide la prova.

## Criteri della prova

La prova è riuscita se, dal telefono:

- dal sito addormentato alla prima pagina con i prezzi passano meno di 2 minuti;
- a sito sveglio ogni pagina si apre in meno di 5 secondi;
- nessun riavvio per memoria in una giornata d'uso;
- i prezzi coincidono con quelli del PC per la stessa rilevazione.

Se solo la watchlist è lenta, i suoi grafici piccoli passano a un punto al
giorno, dal riassunto giornaliero, prima di valutare un altro servizio.

## Parti del codice

- `pricedrop/online.py` (nuovo): scaricamento, sostituzione della copia,
  watchlist dal file, stato da mostrare.
- `pricedrop/config.py`: modalità online e password.
- `pricedrop/web/online.py` (nuovo): password e sola lettura.
- `pricedrop/web/app.py` e modelli: modalità online, pagina di attesa.
- `pricedrop/followed.py`: chiave `solo_posseduta`.
- `.github/workflows/raccolta.yml`: pubblicazione della copia.
- `render.yaml`, `README.md`, `CLOUD.md`.

## Test

- Senza credenziali o con password sbagliata: 401 su ogni pagina; `/health`
  risponde. Password assente o corta: l'app non parte.
- Ogni rotta che modifica risponde 405 e il database resta identico.
- In modalità online non partono scheduler, `gh` né chiamate a CardTrader.
- Scaricamento interrotto, file rovinato o rete assente: resta la copia di
  prima. Senza una copia precedente compare la pagina di attesa.
- Sostituzione durante una lettura: la pagina in corso finisce.
- `seguite.json` rovinato o assente: il sito funziona e segnala il problema.
- Carta solo posseduta: non compare nella watchlist online.
- Senza `PRICEDROP_ONLINE` i test esistenti danno lo stesso esito di oggi.
