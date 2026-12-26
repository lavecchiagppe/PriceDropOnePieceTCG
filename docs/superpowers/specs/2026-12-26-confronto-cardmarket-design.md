# Confronto prezzi con Cardmarket

Data: 2026-12-26. Stato: approvato e realizzato.

## Perché

Oggi lo sconto di una carta si misura solo contro le altre inserzioni di
CardTrader. Se tutto CardTrader è caro, uno sconto sembra più grande di quello
che è; se è a buon mercato, un affare vero passa inosservato. Per decidere un
acquisto manca il confronto con Cardmarket.

## Obiettivi

- Vedere, accanto al minimo CardTrader, il prezzo Cardmarket e lo **sconto
  reale** rispetto a quello.
- Trovarli nella pagina della carta, nella watchlist, nella tabella delle
  occasioni e negli avvisi.
- Conservare il dato giorno per giorno, anche per ogni avviso registrato, così
  da poter decidere più avanti se filtrare gli avvisi poco convenienti.

## Fuori dal progetto

- Nessun avviso viene aggiunto, tolto o riordinato: cambia solo il testo.
- Niente lettura delle pagine o delle singole offerte di Cardmarket.
- Niente grafico storico Cardmarket, link al sito, spedizione o commissioni.
- La copia di sicurezza nel cloud, che oggi fallisce per la dimensione del
  database, è un lavoro separato.

## Cosa non deve succedere

- Un problema di Cardmarket non deve mai fermare la raccolta o un avviso.
- Un prezzo mancante, vecchio o di edizione incerta non deve sembrare sicuro.

## Modi considerati

1. **Listino giornaliero pubblico (scelto).** Un file al giorno, senza account.
   Stabile e leggero, ma senza singole offerte, condizione o lingua.
2. **Offerte in tempo reale.** Più precise, ma l'API è riservata ad app
   autorizzate e venditori professionali, e leggere il sito sarebbe fragile.
3. **Solo un link a Cardmarket.** Minimo lavoro, ma il confronto resta a mano.

## La fonte

`https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_18.json`

Verificato il 2026-12-26: circa 3 MB, 14.222 prodotti, generato alle 02:44 ora
italiana. Campi usati: `createdAt`, `idProduct`, `avg7`, `trend`, `low`. I
prezzi sono in euro e vanno convertiti in centesimi.

Tutte le 233 carte con storico prezzi hanno almeno un codice presente nel
listino. I codici sono già nella colonna `cards.cardmarket_ids`.

## Regole

**Quale codice.** Si usa sempre il primo; se non è nel listino il confronto non
c'è, senza ripiegare sul secondo. Nei set con due codici il primo appartiene
sempre alla stessa espansione Cardmarket. Nelle cinque carte seguite con due
codici è stato inserito da uno a poco più di due mesi dopo il secondo. È
coerente con edizione inglese (primo) e giapponese (secondo), ma è una
deduzione, non un dato dichiarato da Cardmarket.

**Edizione incerta.** Le carte con un solo codice, fra cui tutto OP18 ed EB05,
mostrano il prezzo con la dicitura "edizione da verificare".

**Quale prezzo.** `avg7`, la media a 7 giorni. Se manca o vale zero si usa
`trend`, e l'etichetta lo dice. Se mancano entrambi, il confronto non c'è.
`low` si salva ma non si mostra: può essere una carta rovinata o in un'altra
lingua.

**Sconto reale.** `1 - minimo CardTrader / prezzo Cardmarket`. Se il risultato
è negativo si scrive "su Cardmarket costa meno", con la percentuale di quanto
CardTrader è più caro.

**Dato vecchio.** Oltre 3 giorni il prezzo conta come non disponibile.

## Cosa si vede

- **Pagina della carta:** un riquadro "Cardmarket, media 7 giorni" con prezzo,
  sconto reale e data del listino.
- **Watchlist e occasioni:** una colonna "Cardmarket" con prezzo e, sotto, lo
  sconto reale. L'ordine delle righe non cambia. Senza dato compare "-".
- **Avvisi**, per tutte e tre le regole, una riga in più:

```text
Occasione: Nico Robin
16.52 EUR (riferimento mercato 25.30 EUR)
Sotto del 35%, risparmio 8.78 EUR
Cardmarket 18.91 EUR (media 7 giorni): sconto reale 13%, edizione da verificare
```

Senza un prezzo valido la riga non compare e l'avviso parte come oggi.

## Come funziona

**Modulo nuovo `pricedrop/cardmarket.py`.** Scarica e legge il listino, sceglie
codice e prezzo, calcola lo sconto. Pagine e avvisi usano lo stesso calcolo.

**Quando scarica.** All'inizio di `collect`, prima di aprire la transazione
principale, solo se il listino di oggi (UTC) manca e l'ultimo tentativo risale
ad almeno un'ora prima. L'ora del tentativo sta in `meta`. Così i cicli dopo
mezzanotte, che trovano ancora il file di ieri, riprovano senza insistere.

**Errori.** Tempo massimo 20 secondi. Errore di rete, formato inatteso o listino
vuoto: un avviso nel log e la raccolta prosegue con l'ultimo dato valido.

**Dati.**

- Tabella `cardmarket_prices`: `blueprint_id`, `day` (data di `createdAt`),
  `product_id`, `avg7_cents`, `trend_cents`, `low_cents`. Chiave
  `(blueprint_id, day)`. Una riga per ogni carta nota con il primo codice nel
  listino, oggi al massimo circa 1.400 al giorno.
- Colonna facoltativa `alerts.cardmarket_cents`: il prezzo usato nell'avviso,
  aggiunta con `LATER_COLUMNS`.

Una carta appena scoperta riceve il primo prezzo dal listino successivo, quindi
può aspettare circa un giorno.

**Dal cloud al PC.** `cardmarket_prices` si aggiunge a `_MERGE_PLAN`, dopo
`cards`, con chiave `(blueprint_id, day)`. Il codice attuale salta già le
tabelle assenti in un database remoto più vecchio.

**Configurazione.** Sezione `[cardmarket]` in `config.toml`: `enabled = true` e
`max_age_days = 3`. Con `enabled = false` non si scarica e non si mostra nulla.

## Verifiche

Test senza rete, con un listino finto:

- primo codice scelto, anche quando manca dal listino; codice unico segnato
  come incerto;
- `avg7`, ripiego su `trend`, prezzo assente o zero;
- sconto positivo e negativo; listino troppo vecchio;
- un solo scaricamento al giorno, e nuovo tentativo solo dopo un'ora;
- errore di rete o formato errato: raccolta riuscita e avviso inviato;
- riga presente nei tre tipi di avviso e assente senza dato;
- prezzo salvato con l'avviso;
- sincronizzazione, anche da un database remoto senza la tabella nuova;
- pagine con dato, senza dato e con la funzione spenta.

Poi l'intera suite esistente e una prova con il listino vero su una copia del
database.

## Lasciato a chi costruisce

Nomi interni, disposizione di dettaglio e stile, seguendo quelli già in uso.
Aggiornare `README.md` e il passaggio di `SPEC.md` che esclude Cardmarket,
rimandando a questo documento.
