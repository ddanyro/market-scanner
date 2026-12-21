# Oportunități Swing V2

**Versiune experimentală.** În portofoliu, după ordine, secțiunea are propriile scenarii. Nu emite alerte, nu trimite ordine și nu intră în selecția AI. Pentru fiecare simbol pot exista mai multe strategii. Cantitățile se evaluează individual, ca alternative. Nu se adună.

## Ce folosește

- La recalcularea unui simbol, scannerul reutilizează barele zilnice închise, ajustările din swing_trials, indicele de referință și Technical Events. Modurile scurte pot păstra simboluri vechi fără câmpul Swing_V2 până la reîmprospătarea watchlistului.
- Motorul acceptă și WAIT sau AVOID. Cele trei strategii inițiale rulează separat în V1. V2 reevaluează aceleași familii cu reguli proprii și încă șapte configurații. Nu folosește scorul V1.
- Regimul SUA se bazează pe SPX, NDX, DJI, RUT, VIX, sectoare și participare. Datele absente se indică separat. Pentru România rămân regimul TVBETETF și filtrul de lichiditate BVB. Finviz Groups este o verificare separată. Randamentele sectoriale 1/5/20 sunt calculate din ETF-uri. Dacă nu există participare istorică, recuperarea estimată folosește participarea sectoarelor ca aproximare.
- TP1 este prima rezistență observată. TP2 poate fi o a doua rezistență, un nod estimat de volum sau o interpolare până la proiecție. TP3 este proiecția amplitudinii, dacă rămâne un nivel distinct. O liniuță marchează date insuficiente sau o țintă absentă. Zonele de volum folosesc prețul tipic zilnic. Nu avem registrul tranzacțiilor pe nivel de preț.
- Stopul inițial include invalidarea structurală, un buffer de 0,25 ATR și o distanță minimă dată de maximul dintre 1,5 ATR, mediana intervalelor reale și volatilitatea zilnică pe 60 de ședințe în preț. Variantele analizate separat pot fi mai strânse. Parametrii și pragurile sunt ipoteze.
- Scorul împarte suma ponderată la ponderea acoperită. Acoperirea este suma ponderilor pentru componentele disponibile. Încrederea este o etichetă de calitate. Nu există probabilități calibrate.
- O scanare integrală actualizează suplimentar până la opt simboluri prin rotație, pentru istoric intraday, raportări și titluri de știri. O mențiune în știri cere verificare. Pot exista alarme false și evenimente omise. Expirările și rebalansările sunt marcaje calendaristice orientative. Barele intraday folosesc programul obișnuit, fără calendar complet de ședințe scurtate. Volumul zero raportat în afara ședinței poate însemna lipsă de date.
- Registrul swing_v2_events.json conține date publice publicate până la momentul deciziei. Pentru GSAT, [comunicatul din 14 aprilie 2026 depus la SEC](https://www.sec.gov/Archives/edgar/data/1018724/000110465926042880/tm2611746d1_ex99-1.htm) stabilește un plafon de 90 USD, cu opțiune în acțiuni, proratare și posibile ajustări. Nu este o garanție a sumei plătite. Semnalul rămâne blocat. Actualizarea termenilor necesită verificarea documentelor noi.

## Surse suplimentare și protecția datelor

SWING_V2_EVENTS acceptă calea către un JSON cu înregistrări ca în registrul public. Câmpurile known și date sunt date ISO distincte, iar until poate închide o alertă. SWING_V2_INTRADAY acceptă calea către un CSV cu symbol, timestamp UTC și Volume pe intervale uniforme.

P&L lunar se calculează în EUR pentru ultima zi din luna curentă prezentă în istoricul IBKR și în istoricul fiecărui cont Tradeville. Panoul arată data și contribuția fiecărui cont. Un istoric marcat vechi permite afișarea rezultatului istoric, dar blochează dimensionarea. Soldul curent și istoricul lunar se verifică separat.

- Tradeville folosește variația valorii ajustate pentru aporturi și retrageri față de ultima observație din luna precedentă. Conversia folosește cursul din raportul Tradeville.
- IBKR folosește raportul lunar Flex în EUR, cu transferuri nete explicite. În PortfolioAnalyst verificăm zilnic dacă valoarea contului corespunde randamentului cumulat aplicat valorii inițiale, cu o toleranță de doi cenți. Dacă seriile diferă, folosim numai datele confirmate anterior sau raportul Flex pentru perioada acoperită.
- Pentru un BUY cu stop de protecție legat de ordin, riscul este diferența dintre prețul de intrare și stop înmulțită cu volumul și cursul în EUR. Un prag BUY STOP declanșează intrarea. Doar un ordin SELL asociat care acoperă întreaga cantitate confirmă protecția. Stopul propus din watchlist oferă doar o simulare și nu deblochează cantitățile.

SWING_V2_POLICY este un obiect JSON opțional furnizat privat prin mediu sau prin secretul GitHub omonim. Nu introduce date de cont în Git. as_of trebuie să corespundă zilei din București pentru valorile zilnice. Când sunt introduse împreună, realized (rezultatul realizat lunar) și unrealized_change (variația lunară a rezultatului nerealizat) înlocuiesc totalul automat în EUR. pending_risk poate furniza rezerva totală a ordinelor neexecutate, cel puțin cât riscul confirmat. Obiectivul target este opțional.

Exemplu fictiv pentru configurare, fără date de cont

```json
{"as_of":"2026-12-21","realized":-350,"unrealized_change":-125,"pending_risk":75,"risk":100,"loss_limit":2000,"tolerance":500,"target":1500,"fx_shock":0.01}
```

Obiectivul și toleranța nu cresc bugetul. Bugetul disponibil scade cu pierderea lunară, expunerea până la stopuri și riscul rezervat. Profitul nu îl majorează. În lipsa datelor necesare, modulul nu propune cantități. IBKR și fiecare cont Tradeville au limite de cash separate. Ordinele fără proprietar unic rezervă conservator capital la fiecare cont al brokerului. Un coeficient de corelație de cel puțin 0,8 sau un istoric insuficient opresc dimensionarea. Simularea generică din grafic și calculul de portofoliu au scopuri diferite. Cel din grafic nu include limitele contului.

## Cercetare și reproducere

Pentru evaluarea locală fără sincronizare

```bash
.venv/bin/python run_shadow_maintenance.py --only swing-v2 --offline --force
```

Pentru fluxul existent cu sincronizarea raportului agregat

```bash
./run_shadow_research.sh --only swing-v2
```

Sarcina este opțională. Nu schimbă durata evaluării implicite Enhanced. Istoricul V2 păstrează prima observație pe simbol, strategie și ședință, componența zilnică și barele observate ulterior în starea privată. Simularea începe după data observării, așteaptă 22 de ședințe și contorizează separat istoricul lipsă. A nu se interpreta lipsa rezultatelor unui simbol dispărut drept randament zero.

Pentru experimentul istoric pe fișierele locale Yahoo Finance, fără acces la broker

```bash
.venv/bin/python swing_v2_research.py --history-dir .shadow_research_cache/swing-v2/daily --symbols AMT GSAT CCI VZ CVNA DRS ATI VST --output .shadow_research_cache/swing-v2/diagnostic
```

Fișierele locale v2_<simbol>.csv sunt serii ajustate din yfinance history(period="5y"), cu Date, Open, High, Low, Close, Volume pentru cele opt acțiuni, SPY, QQQ, cei patru indici, VIX și 11 ETF-uri sectoriale. Fișierele v2earn_<simbol>.csv provin din get_earnings_dates. Raportările publicate sunt folosite abia din ziua următoare. Cache-ul complet rămâne local. Testele includ ultimele 260 de ședințe din cele opt acțiuni și S&P 500.

## Interpretarea raportului diagnostic_20261218.json

Date până la 18 decembrie 2026. Eșantion ales retrospectiv, fără univers complet de companii dispărute, fără serii istorice complete de breadth, spread, știri și evenimente. Se folosesc prețuri ajustate retrospectiv și clasificarea sectorială disponibilă acum. Aceste limite împiedică validarea fără bias de supraviețuire.

| Orizont maxim | V1 tehnic, R mediu | V2, R mediu | V2 net | SPY | QQQ |
|---|---:|---:|---:|---:|---:|
| 3 | −0,034 | +0,080 | −0,37% | 0,00% | +0,01% |
| 5 | −0,279 | +0,092 | −0,23% | +0,04% | +0,18% |
| 10 | −0,285 | +0,565 | +2,43% | +0,66% | +0,99% |
| 15 | −0,349 | +0,680 | +3,51% | +0,60% | +1,05% |
| 20 | −0,394 | +0,779 | +4,15% | +0,35% | +0,61% |

Cele 24 de intrări simulate V2 și cele 6 V1 folosesc stopul inițial fix. V1_setup testează numai configurațiile tehnice originale cu R/R de cel puțin 2. Nu reconstituie filtrele istorice complete V1. raw_setup analizează separat configurațiile înainte de selecție, fără preț maxim și excluzând evenimentele corporative blocante. Benchmarkurile folosesc deschiderea zilei de intrare și închiderea zilei de ieșire. Nu reproduc ora exactă a execuției. Comparațiile sunt medii pe tranzacție, nu randamentele unui portofoliu. Unele semnale se suprapun. R măsoară distanța inițială până la stop. R mediu și randamentul procentual pot avea semne diferite.

Modelul presupune 10.000 unități de capital în moneda simulării, risc de bază 0,25%, comision de 1 pe sens, spread total 10 puncte de bază și slippage 5 puncte pe sens. Stopul are prioritate când aceeași lumânare atinge ambele limite. Simularea nu creditează ținta la intrare. Un gap prin stop poate produce o pierdere mai mare de 1R. Drawdownul folosește rezultatele închise pe un singur loc fără suprapuneri. MAE și MFE sunt estimări zilnice. O oprire prematură înseamnă că ținta ar fi fost atinsă într-o ședință ulterioară din orizontul testat.

Calibrarea RECOVERY încearcă trei valori, cu ferestre de test de 126 de ședințe și separarea rezultatelor viitoare de antrenare. Nu s-au acumulat 30 de exemple eligibile de antrenare pe acțiuni. Testul separat pe SPY are doar patru observații de test după selecția pragului. Pragul implicit și ponderile nu sunt optimizate pe aceste rezultate.
