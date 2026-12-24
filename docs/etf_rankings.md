# ETF-uri retail în Swing V2

La `update_all` (modul `all`), scannerul citește primele zece rezultate din
[ultima săptămână](https://etf-uri.ro/tip_retail/interval_1w),
[ultimele patru săptămâni](https://etf-uri.ro/tip_retail/interval_4w) și
[ultimul an](https://etf-uri.ro/tip_retail). Clasamentele includ și ETP-uri.
Data din antet este data preluării. Randamentele sunt cele publicate de sursă.

Fiecare fișă apare o singură dată. Linkul Tradeville și moneda din fișă
identifică listarea, iar asocierea se reverifică după 30 de zile. Datele
se păstrează în `swing_v2_etfs`. O eroare la un clasament păstrează ultima
copie validă a acestuia. O copie de rezervă sau mai veche de patru zile
apare ca arhivă. Instrumentul rămâne evaluabil dacă apare în alt top actual.

În Portofoliu → ETF-uri și ETP-uri · Swing V2, filtrele sunt independente
de acțiuni. Poți căuta un simbol, un fond sau un ISIN. Apasă simbolul marcat
cu ↗ pentru grafic și rândul pentru clasamente, sursă și detaliile evaluării.
„Fără configurație” înseamnă că analiza nu a găsit o strategie aplicabilă.
„Date insuficiente” include listări neconfirmate, arhive și istoric prea scurt
sau invalid. Evaluarea cere minimum 65 de ședințe valide.

Pentru listările internaționale, ordinea este IBKR MCP, IBKR TWS, apoi
datele valide din favorite sau Yahoo Finance. Fiecare sursă IBKR încearcă
mai întâi cache-ul. Conectarea TWS este locală, cu `--tws`. Fiecare sursă IBKR
caută întâi listarea cerută. Dacă aceasta lipsește, acceptă pentru ETF-urile
europene o altă listare europeană a aceluiași ISIN în aceeași monedă.
MCP folosește rezultatele căutării după ISIN. Când lipsește moneda din
contract, verificăm metadatele Yahoo pentru simbolul și bursa alternative.
TWS trebuie să confirme explicit ISIN-ul și moneda. Nu combinăm ședințe
de pe burse diferite. Rândul și graficul identifică sursa alternativă.
Prețurile, volumele și nivelurile simulate aparțin acelei listări.
Pentru BVB se păstrează fluxul local existent.

La evaluarea internațională, dacă închiderea raportată depășește intervalul
zilei cu cel mult jumătate din amplitudinea mediană a ultimelor 20 de
ședințe (minimum cinci), intervalul se extinde până la închidere.
Fișa indică numărul acestor ajustări. După o abatere mai mare, analiza
folosește doar seria validă ulterioară. Datele sursă rămân intacte.

Fiecare rând arată primul
scenariu în ordinea Swing V2 pentru fiecare instrument. Evaluarea folosește
contextul BVB pentru listările locale și contextul SUA pentru celelalte.
Acesta este un reper aproximativ pentru instrumentele internaționale.
Includerea în top nu adaugă instrumentul în favorite, în istoricul simulărilor
de acțiuni sau în recomandările principale. Un instrument deja în favorite
își păstrează evaluarea obișnuită.

Local și în GitHub Actions, cererile către etf-uri.ro au implicit 30 de
secunde pentru conectare și 300 de secunde între tranșele de date primite.
Poți modifica timpul de citire cu `ETF_TIMEOUT_SECONDS=90 ./update_all.sh`.
Pe GitHub limita maximă este de 300 de secunde. Setarea nu afectează
furnizorii de cotații.
