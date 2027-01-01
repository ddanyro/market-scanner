# Market Scanner Tradeville Bridge

Extensie Chrome read-only care folosește sesiunea deja autentificată din
`portal.tradeville.ro` și livrează local snapshoturi pentru Market Scanner.
Nu conține comenzi de creare, modificare sau anulare a ordinelor.

## Instalare (o singură dată)

1. Deschide `chrome://extensions`.
2. Activează **Developer mode**.
3. Apasă **Load unpacked** și selectează directorul `tradeville_bridge`.
4. Deschide și autentifică `https://portal.tradeville.ro/portal/app/portfolio`.
5. Păstrează cel puțin o filă Tradeville deschisă când rulezi
   `./update_portfolio.sh`.

După instalare sau după modificarea extensiei, apasă **Reload** pe cardul ei.
Insigna extensiei devine `ON` când bridge-ul este activ în fila Tradeville.
După trecerea la versiunea 1.6.0, reîncarcă și fila Tradeville pentru a elimina
bucla veche a extensiei. Joburile expirate sunt acum eliberate automat; un
răspuns întârziat al unui job vechi nu poate bloca sau înlocui jobul nou.
Mesajul „extensia a preluat jobul” confirmă numai legătura locală, nu loginul
Tradeville. Timeoutul precizează dacă jobul a fost preluat sau nu.

La fiecare rulare, `tradeville_bridge.py` ascultă temporar numai pe
`127.0.0.1:43129`. Extensia preia jobul, citește prin WebSocket ambele persoane
Tradeville și trimite înapoi datele de portofoliu, ordine, cont și istoricul
`graf_pers_brut`. Istoricul este filtrat automat de la prima dată NAV
disponibilă în IBKR și păstrează separat NAV, cash, NAV ajustat cu transferuri
și performanța rezultată.

În caz de browser închis sau sesiune expirată, fișierele existente nu sunt
șterse și `tradeville_sync_status.json` este marcat cu eroarea curentă.
Dacă endpointul istoric `graf_pers_brut` nu răspunde, pozițiile și ordinele
curente sunt sincronizate în continuare, iar bridge-ul reutilizează numai
ultimul istoric grafic valid din snapshotul local criptat.

## Poziții pe conturi

Portofoliul păstrează câte un rând pentru fiecare combinație broker–cont–simbol.
Dacă două conturi dețin TVBETETF, apar două rânduri cu eticheta contului,
cantitatea, costul și profitul proprii. Totalurile includ ambele poziții.
Graficele, ordinele, stopurile și preferințele locale sunt asociate contului,
nu doar simbolului; o preferință fără cont identificabil nu este copiată
automat la toate conturile.

După actualizarea codului, rulează local `./update_portfolio.sh` pentru a
reconstrui portofoliul și dashboardul. Simpla publicare a codului nu repară
un `portfolio.csv` vechi care conține numai una dintre poziții. Dacă bridge-ul
nu răspunde, reconstrucția folosește ultimul snapshot valid disponibil, nu
date live confirmate.

Evaluarea pozițiilor Tradeville folosește prețul din snapshotul contului,
în moneda lui, convertit o singură dată în EUR. Un preț IBKR din metadate
expirate sau o actualizare ulterioară a cotațiilor de cercetare nu îl
suprascrie. Istoricul pentru indicatori rămâne separat de prețul de evaluare;
`Valuation_Source` și `Valuation_As_Of` păstrează sursa și data snapshotului.


## Istoric ETF în update_all

Începând cu 1.6.0, o cerere separată de portofoliu folosește comanda
read-only `graficdata` pentru listările internaționale din etf-uri.ro
fără istoric MCP valid pe bursa cerută. Lasă deschis portalul autentificat.
Datele de cont și ordinele nu sunt solicitate de acest job. Dacă extensia
nu răspunde, scanarea continuă cu celelalte surse. Poți dezactiva citirea
locală prin `TRADEVILLE_WS_SYNC_ENABLED=false`.

Scannerul păstrează până la 300 de ședințe încheiate, cu volum pozitiv,
în `swing_v2_etfs.tradeville_cache` din starea privată a dashboardului.
GitHub Actions citește doar istoricul salvat pentru același simbol, ISIN și
monedă. Nu necesită sesiune de broker. O serie cu mai puțin de 65 de ședințe
sau cu ultima observație mai veche de patru zile nu intră în analiză.
