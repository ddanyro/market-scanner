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

În Portofoliu → Oportunități Swing V2 → ETF-uri retail, tabelul arată primul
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
