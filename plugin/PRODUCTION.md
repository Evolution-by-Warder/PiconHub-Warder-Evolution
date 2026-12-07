# PiconHub — ostrá prevádzka

Aktuálne stabilné vydanie: **0.1.65**. Pozri [prehľad vydania a kontrolný súčet](../docs/CURRENT-RELEASE.md). Verejná adresa pre staršie klienty zostáva kompatibilná; [PR #155](https://github.com/Evolution-by-Warder/PiconHub-Warder-Evolution/pull/155) zjednotil jej manifest s hlavným kanálom bez zmeny balíka.

## Historický záznam: PiconHub 0.1.38

Štyri nezávislé profily pre sťahovanie piconov. Každý si pamätá vlastné nastavenia satelitov a poskytovateľov, rozlíšenia, pozadia, režimu a cieľového priečinka. Na spracovanie možno označiť ľubovoľný jeden, dva, tri alebo všetky štyri profily.

Zelená fajka označuje profil zaradený na spracovanie; modrá záložka profil otvorený na úpravu. Šípky ←/→ prepínajú profily, ↑/↓ a OK upravujú nastavenia, tlačidlo 0 pridá alebo zruší fajku. Zelené Stiahnuť (počet) spracuje iba označené profily. Bez označenia sa nič nespustí. Nastavenia aj označenia sa zachovajú po stiahnutí a reštarte GUI.

Po aktualizácii reštartujte GUI. Z verzie 0.1.32 je potrebná jednorazová ručná inštalácia krátkeho IPK cez existujúcu inštaláciu, bez odinštalovania. Neskoršie podporované verzie používajú bežný aktualizačný kanál.

Verejný IPK zostáva bajtovo zhodný s overeným balíkom: **2 883 764 bajtov**, SHA256 `e3ed6fb2568877dbce6fde1cbbf1f4150b0c28174a194fec31fbe82808812c1e`. Vnútorná identita `enigma2-plugin-extensions-piconhub-warder-evolution`, nastavenia, picony a autorské údaje zostávajú zachované. Žiadny dlhý prechodový balík sa nevytvára.

[Strojový záznam](production.json) · [Overenie](BUILD-STATUS.md). Kompletné fyzické overenie všetkých funkcií na prijímači sa netvrdí.
