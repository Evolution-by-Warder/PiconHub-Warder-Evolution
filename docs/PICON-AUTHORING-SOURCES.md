### Lokálne nástroje po oddelení zdrojov piconov

Na grafické porovnanie použi súkromný checkout zdrojov. Jeho adresár
`main/` (podľa `SOURCE-RECEIPT.json`) je koreň pre voľbu `--source-root`:

```text
python3 plugin/tools/build_vivacom_review.py --source-root /cesta/zdroje/main
python3 plugin/tools/audit_vhannibal_nov2026.py --source-root /cesta/zdroje/main
```

Alternatívou je lokálna premenná `WARDER_PICON_SOURCE_ROOT`. Nástroje si
nepýtajú prístupové údaje a súkromné zdroje nezverejňujú. Použiť sa dá aj
doterajší checkout, kým obsahuje príslušné zdrojové súbory. Verejné kontroly
naďalej používajú svoje vlastné vstupy; súkromný checkout im neposkytujeme.
