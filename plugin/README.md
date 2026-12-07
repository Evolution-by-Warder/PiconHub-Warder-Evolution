# PiconHub Warder Evolution – Enigma2 plugin

PiconHub poskytuje sťahovanie a správu satelitných piconov, providerov, DAB/DAB+, DVB-T CZ/SK a DTT ITALIA.

**Runtime:** `/usr/lib/enigma2/python/Plugins/Extensions/WarderPiconHub/`

**Aktuálne stabilné vydanie:** [0.1.65](../docs/CURRENT-RELEASE.md). Rozhranie, nastavenia, hodiny a aktualizačné dialógy majú 21 jazykov. Overenie verejného vydania a aktualizačných kanálov sa riadi súbormi `plugin/PRODUCTION.md`, `plugin/update/` a `plugin/TESTOVANIE.md`, ak sú v repozitári dostupné.

## Ovládanie

- Vyberte jeden alebo viac profilov. Sťahovanie spracuje len označené profily.
- Vyberte satelitné pozície/poskytovateľov, DAB alebo DVB-T, veľkosť a pozadie podľa dostupnosti.
- Nastavte cieľ na interné úložisko, HDD, USB alebo vlastný priečinok.
- Zelené tlačidlo spustí sťahovanie, červené zatvorí, žlté otvorí aktualizáciu, modré informácie.
- Kontroly kontrolných súčtov a bezpečná inštalácia chránia používateľské súbory.

## Vývoj

```sh
PYTHONPATH=plugin/src python3 -m unittest discover -s plugin/tests -v
```

IPK sa pre dátové, manažérske ani dokumentačné zmeny nezostavuje. Softvérové vydanie používa existujúci schvaľovací proces podľa [AGENTS.md](../AGENTS.md), nie priamy build z tohto návodu.

Satelitné, DAB a terestriálne picony zostávajú samostatnými katalógmi a ZIP balíkmi. Neprebiehajú žiadne automatické zmeny používateľských súborov mimo potvrdenej akcie.
