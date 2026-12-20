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

## Strategii swing în testare

Rulează `.venv/bin/python swing_replay.py --trials` pentru comparația pe piețe,
strategii și reguli de ieșire. În dashboard, deschide „Strategii swing în testare”
în zona recomandărilor. Rezultatele comparative apar după înregistrarea primelor
scenarii. Aceste scenarii rămân separate de BUY, EXIT, recomandările AI, notificări
și ordinele brokerilor. Modul fără `--trials` folosește în continuare istoricul
recomandărilor obișnuite.

La scanare folosim ședințe încheiate, minimum 205 bare, SMA50 în urcare față de
acum cinci ședințe și preț peste SMA50 și SMA200. Pentru 10, 20 și 60 de ședințe,
calculăm rata zilnică geometrică a raportului acțiune/indice pe aceleași date.
Toate trei trebuie să fie pozitive. Referințele sunt S&P 500 și TVBETETF.
Intrarea simulată este un STOP cu 0,1% peste maximul confirmării. Stopul de
protecție este sub structură cu 0,25 ATR. Riscul inițial trebuie să fie sub 10%,
iar raportul recompensă/risc de cel puțin 2 la intrarea propusă.

| Strategie | Confirmare | Țintă tehnică |
|---|---|---|
| Revenire | Corecție pe volum redus lângă SMA20, SMA50 sau suport, închidere peste maximul anterior, RSI 40–65 | Maximul precedent pe 20 de ședințe |
| Depășirea rezistenței | Consolidare, contracția amplitudinii, închidere cu cel mult 1 ATR peste rezistență, RSI 50–75, volum de minimum 1,3 ori mediana | Rezistența plus înălțimea consolidării |
| Continuare | Sector lider SUA, forță relativă accelerată, cinci ședințe peste SMA20, impuls pe volum cel puțin median, RSI 50–70 | Cel mult 4 ATR, plafonată la rezistența anterioară dacă este deasupra prețului |

Regimul selectiv înjumătățește riscul, iar regimurile defensiv și necunoscut
blochează scenariile noi. În SUA sectoarele în deteriorare sunt excluse, cele
fără statut de lider primesc 75% din bugetul regimului. În BVB se aplică plafonul
de lichiditate al emitentului, volum cel puțin median (1,5 ori la breakout)
și spread de maximum 1%. Peste 0,5% bugetul se înjumătățește. Dacă lipsesc
atât spreadul, cât și perechea bid/ask, simularea presupune 1%, marchează
ipoteza și înjumătățește bugetul. Costul efectiv poate fi mai mare.
Consensul analiștilor nu condiționează aceste teste. Prețurile ajustate sunt
folosite dacă sursa le furnizează. Pentru date declarate explicit brute,
ajustarea locală necesită coloanele de dividende și splituri. Evenimentele
absente din sursele BVB nu pot fi reconstruite în mod sigur.

### Simulare și limite

Prima observație a fiecărui scenariu se păstrează în `swing_trial_history`,
o singură dată per simbol, strategie și ședință. Barele închise ale simbolurilor
urmărite sunt arhivate în moneda nativă în `swing_trial_bars` din starea privată.
Prima execuție posibilă este după data înregistrării. Nu reconstruim retroactiv
regimul sau sectorul din date curente. Lipsa unor bare, modificările ulterioare
ale seriilor ajustate și dispariția unui simbol pot afecta simularea.

Varianta „Inițială” folosește regulile simulatorului descrise mai sus.
Varianta „În trepte” păstrează stopul inițial, înregistrează atingerea +1R,
ridică stopul la intrare la +1,5R și vinde jumătate la +2R dacă ținta finală
nu a fost atinsă. R este distanța dintre execuție și stopul inițial.
Stopul ulterior urmărește închiderea minus două ATR și minimul ultimelor
trei ședințe cu marjă de 0,25 ATR. Folosim nivelul mai larg, fără coborârea
stopului anterior. Ajustările se aplică din ședința următoare. Fără atingerea
+1R și cu închidere la sau sub intrare după minimum cinci ședințe SUA sau
șapte BVB, ieșirea simulată are loc la următoarea deschidere.

Ambele variante au aceleași limite experimentale. Fiecare piață are registre
separate pentru strategiile individuale și unul comun („Împreună”). Valorile
de mai jos sunt ipoteze de simulare și nu schimbă limitele conturilor reale.

| Parametru | Implicit | Aplicare |
|---|---:|---|
| `--risk-pct` | 0,25% | Risc de bază per tranzacție, cu costurile de intrare și ieșire |
| `--total-risk-pct` | 1% | Riscul cumulat până la stopurile pozițiilor deschise |
| `--sector-pct` | 20% | Valoare maximă alocată unui sector |
| `--monthly-loss-pct` | 3% | Pierdere lunară față de capitalul inițial al lunii plus riscul deschis |
| `--correlation-limit` | 0,8 | Respinge corelații cel puțin egale cu limita sau imposibil de evaluat pe 20–30 de randamente comune anterioare |

Aceste limite restrâng intrările simulate. Salturile de preț pot duce la pierderi
mai mari. Riscul real afișat în dashboard folosește ordinele de protecție
identificate pe fiecare cont. Cantitățile fără stop verificabil sunt semnalate separat.
