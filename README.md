# PiconHub Warder Evolution

Správca piconov Enigma2 pre OpenATV a OpenPLi.

## Aktuálne stabilné vydanie

[Aktuálna overená verzia a základný podpísaný IPK](https://warder-evolution.eu/piconhub.html#download). Aktívne runtime vydanie zaznamenáva [podpísaný manifest](plugin/update/runtime/manifest.json).

## Čo plugin dokáže

PiconHub spravuje picony, malé logá staníc, ktoré Enigma2 zobrazuje v zozname kanálov alebo na informačnej lište. Pomáha vybrať, stiahnuť a aktualizovať vhodné logá bez ručného premenovávania jednotlivých obrázkov.

- **Kolekcie podľa príjmu** | Vyberieš si satelitné pozície, ktoré používaš. Katalóg priraďuje logá podľa servisných referencií staníc a ponúka aj samostatné kolekcie pre vybrané pozemné stanice, DAB/DAB+ a poskytovateľov. Rozsah závisí od aktuálneho katalógu.
- **Rozmer a pozadie pre tvoj skin** | Podľa dostupnosti zvolíš 50×30, 220×132 alebo 400×240 a priehľadné, biele, čierne alebo zrkadlové (Mirror Glass) pozadie. Pre podporované kombinácie sú dostupné aj farebné sklenené rámy. Ak skin potrebuje inú sadu pre druhú obrazovku alebo iné úložisko, môžeš si uložiť až štyri samostatné profily. Miestom uloženia môže byť aj USB, disk alebo vlastný priečinok.
- **Aktualizácia kolekcie log** | Keď sa stanica premenuje alebo zmení logo, v PiconHube aktualizuješ príslušnú kolekciu. Plugin pri sťahovaní overuje integritu balíkov a snaží sa zachovať vlastné picony. Horná lišta ukazuje osem naposledy pridaných alebo aktualizovaných log.

<details>
<summary>English</summary>

PiconHub manages picons, the small station logos Enigma2 shows in the channel list or infobar. It helps select, download and update the right logos without manually renaming individual images.

- **Collections by reception type** | Select the satellite positions you use. The catalogue matches logos to service references and also offers separate collections for selected terrestrial stations, DAB/DAB+ and providers. Coverage depends on the current catalogue.
- **Size and background for your skin** | Depending on availability, choose 50×30, 220×132 or 400×240 with a transparent, white, black or Mirror Glass background. Coloured glass frames are available for supported combinations. Keep up to four independent profiles for different sets or storage locations. You can use a USB drive, a disk or a folder of your choice.
- **Keep your logo sets up to date** | When a station changes its name or logo, update the relevant collection in PiconHub. The plugin checks package integrity and is designed to preserve your custom picons. The top strip shows the eight most recently added or updated logos.

</details>

<details>
<summary>Deutsch</summary>

PiconHub verwaltet Picons, die kleinen Senderlogos in der Enigma2-Senderliste oder Infoleiste. Passende Logos lassen sich auswählen, herunterladen und aktualisieren, ohne einzelne Bilddateien von Hand umzubenennen.

- **Sammlungen nach Empfangsart** | Wähle die Satellitenpositionen, die du nutzt. Der Katalog ordnet Logos anhand von Servicereferenzen zu und bietet eigene Sammlungen für ausgewählte terrestrische Sender, DAB/DAB+ und Anbieter. Der Umfang hängt vom aktuellen Katalog ab.
- **Größe und Hintergrund für deinen Skin** | Je nach Verfügbarkeit stehen 50×30, 220×132 oder 400×240 mit transparentem, weißem, schwarzem oder Mirror-Glass-Hintergrund zur Wahl. Farbige Glasrahmen sind für unterstützte Kombinationen verfügbar. Bis zu vier unabhängige Profile halten unterschiedliche Sammlungen und Speicherorte getrennt. Auch USB-Stick, Festplatte oder eigener Ordner sind möglich.
- **Logo-Sammlungen aktuell halten** | Wenn ein Sender seinen Namen oder sein Logo ändert, aktualisiere die zugehörige Sammlung in PiconHub. Das Plugin prüft die Paketintegrität und ist darauf ausgelegt, eigene Picons zu erhalten. Die obere Leiste zeigt die acht zuletzt hinzugefügten oder aktualisierten Logos.

</details>

<details>
<summary>Русский</summary>

PiconHub управляет пиконами — небольшими логотипами станций в списке каналов и инфобаре Enigma2. Подходящие логотипы можно выбрать, загрузить и обновить без ручного переименования файлов.

- **Коллекции по типу приёма** | Выбери используемые спутниковые позиции. Каталог сопоставляет логотипы с идентификаторами сервисов и предлагает отдельные коллекции для некоторых эфирных станций, DAB/DAB+ и провайдеров. Покрытие зависит от актуального каталога.
- **Размер и фон для скина** | В зависимости от набора доступны размеры 50×30, 220×132 и 400×240 с прозрачным, белым, чёрным или зеркальным фоном Mirror Glass. Для поддерживаемых комбинаций доступны цветные стеклянные рамки. До четырёх независимых профилей можно настроить для разных наборов или мест хранения, включая USB, диск или собственную папку.
- **Обновление наборов логотипов** | Если станция сменила название или логотип, обнови соответствующую коллекцию в PiconHub. Плагин проверяет целостность пакетов и рассчитан на сохранение пользовательских пиконов. Верхняя панель показывает восемь последних добавленных или обновлённых логотипов.

</details>

[Produktová stránka, galéria a návody](https://warder-evolution.eu/piconhub.html)

## Projekt a autorstvo

Pokračovanie Warder Evolution na základe pôvodného PiconHubu a schválených grafických zdrojov. Pôvodné autorstvo zdrojových diel sa zachováva. Distribučné dáta piconov sa poskytujú zo samostatného podpísaného [dátového katalógu](https://github.com/Evolution-by-Warder/Picons-Warder-Evolution-Data). Informácie o vydaní sú v [plugin/PRODUCTION.md](plugin/PRODUCTION.md).

Názvy siedmich krajín DTT sa zobrazujú podľa zvoleného jazyka rozhrania. Sedem vlajkových ikon vrátane Talianska, výbery a dátový katalóg zostávajú nezmenené.

DAB: vyberajú sa nainštalované pozície. Prenesie sa jeden úplný archív ZIP zvoleného klasického štýlu (Transparent, Black, White alebo Mirror; 220 × 132), z ktorého sa nainštalujú vybrané pozície. Samostatný IPK netreba.

## Inštalácia

Nová inštalácia: [aktuálny podpísaný základný IPK](https://warder-evolution.eu/piconhub.html#download). Po jeho natívnej inštalácii reštartujte GUI, ak to inštalátor vyžaduje, a potom spustite bežnú aktualizáciu pluginu podľa nasledujúceho postupu.

Už nainštalovaný PiconHub: **žlté tlačidlo → Aktualizácia pluginu → Aktualizovať**. Pri podporovanej prírastkovej aktualizácii sa otvorí znovu iba PiconHub, bez reštartu GUI a bez nového IPK. **Zelené tlačidlo** slúži na stiahnutie a aktualizáciu piconov, nie pluginu. Nastavenia, profily a vlastné picony zostávajú zachované.
