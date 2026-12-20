# Simulare swing offline

Din rădăcina proiectului, rulează `.venv/bin/python swing_replay.py`. Scriptul citește
`dashboard_state.json` și afișează rezultatele în JSON. Poți da alt fișier ca prim
argument și poți limita perioada cu `--through YYYY-MM-DD`. Implicit ultima zi
inclusă este ieri, după ora New York. Nu trimite ordine și nu scrie în istoricul Shadow.

Simularea folosește prima apariție a fiecărui plan din `buy_recommendation_history`.
Este necesar tipul ordinului, moneda și nivelurile native de intrare, stop și țintă.
Prețurile zilnice din watchlist sunt reconvertite cu factorul folosit la generarea
graficului. Lipsa acestuia, a simbolului sau a începutului seriei poate exclude
planul. Fereastra graficului este limitată. Simbolurile dispărute din watchlist și
ședințele lipsă pot distorsiona rezultatele. Pentru comparații păstrează aceleași
date de intrare și aceiași parametri.

## Ipoteze de simulare

- Fiecare piață are capital propriu de 10.000 USD sau RON și patru locuri egale.
  `--capital` și `--slots` schimbă aceste valori. Sunt permise doar unități întregi.
  Planurile se procesează cronologic, apoi alfabetic. Se ignoră suprapunerile
  pe același simbol. Încasările din vânzări devin disponibile în ședința următoare.
- Ordinul este activ din prima ședință ulterioară semnalului timp de trei bare
  disponibile (`--validity`). LIMIT se execută la minimul dintre deschidere și limită,
  STOP la maximul dintre deschidere și prag, dacă bara atinge nivelul.
- Dacă aceeași bară permite mai multe interpretări, stopul are prioritate.
  În ziua intrării se permite numai ieșirea pe stop. În zilele următoare atingerea
  țintei închide poziția rămasă. Dacă se atinge doar un risc inițial peste
  execuție, se vinde jumătate, rotunjit în jos. Stopul urcă pentru ședința
  următoare până la închidere minus distanța inițială dintre intrare și stop.
- Costurile implicite sunt 1 unitate monetară per execuție (`--commission`),
  jumătate din spreadul de 10 puncte de bază (`--spread-bps`) și 5 puncte
  de bază pentru alunecare (`--slippage-bps`) pe fiecare sens. Sunt ipoteze
  configurabile. Nu includ taxe fiscale, conversii valutare sau dividende.
- Media netă, rata de câștig și factorul de profit folosesc tranzacțiile închise.
  Factorul de profit rămâne nul când lipsesc pierderile. Scăderea maximă include
  pozițiile deschise evaluate la ultima închidere disponibilă.

Acest scenariu testează mecanica ordinelor cu o regulă explicită de ieșire.
Nu reproduce istoricul deciziilor discreționare sau toate semnalele zilnice EXIT
ale scannerului. Compară separat rezultatele SUA și BVB pe perioade ulterioare
alegerii regulilor.
