# Zadání: AI CNC nástroj pro 3osou frézu s LinuxCNC

## Cíl

Desktopová aplikace v Pythonu, ve které navrhnu díl pro 3osou CNC frézu kombinací klikání v GUI a příkazů v chatu s AI. Výsledek vidím ve 3D náhledu, který můžu natáčet, přibližovat a posouvat. Z modelu aplikace vygeneruje G-code pro LinuxCNC.

První verze (MVP) se soustředí na **ozubená kola a ploché díly pro dřevěné automaty**.

## Technologie

- Python 3.11+
- GUI: PySide6 (Qt)
- 3D náhled: viewer zabudovaný v Qt okně (např. pyvista/pyvistaqt nebo OCP viewer) s ovládáním myší: otáčení, zoom, posun, tlačítka pohledů (shora, zepředu, izometrie)
- Geometrie: CadQuery (export STEP, STL, DXF)
- 2.5D CAM: vlastní implementace nad shapely/pyclipper
- AI: Claude Agent SDK pro Python s vlastními nástroji (tools)
- Ukládání projektu: JSON

## Architektura

- **Model projektu**: polotovar (rozměry, materiál) + seznam prvků (features) s parametry. Uložení do JSON.
- **Příkazy**: každá změna modelu je příkaz (add\_feature, update\_param, move\_feature, delete\_feature). GUI i AI volají stejné příkazy. Historie příkazů umožňuje undo/redo.
- **Geometrie**: z modelu se deterministicky postaví CadQuery těleso. AI nikdy negeneruje G-code ani geometrii přímo, jen volá příkazy s parametry.
- **Validátor**: kontroluje vyrobitelnost na 3 osách a podle nástrojů (průměr frézy vs. mezery a vnitřní rohy, hloubka vs. délka břitu). Chyby ukazuje v GUI i v chatu.
- **CAM**: z geometrie vytvoří dráhy nástroje (obrys s kompenzací, kapsa, vrtání) a G-code s oblouky G2/G3.

## Rozložení okna

- Uprostřed 3D náhled modelu, volitelně se zobrazenými drahami nástroje
- Vlevo seznam prvků (strom)
- Vpravo inspektor parametrů vybraného prvku
- Dole nebo vpravo panel chatu s AI
- Horní lišta: nový/otevřít/uložit, undo/redo, export STEP/STL/DXF, generovat G-code

Výběr prvku v GUI se posílá AI jako kontext (např. „zvětši tohle kolo o 4 zuby“).

## Modul: ozubené kolo (MVP)

Parametry: modul, počet zubů, úhel záběru (výchozí 20°), tloušťka, průměr díry pro hřídel, volitelně odlehčovací otvory.

- Evolventní profil zubů počítaný kódem
- Funkce **soukolí**: zadám dvě kola (počty zubů, společný modul) a aplikace je umístí na správnou osovou vzdálenost m·(z1+z2)/2 a ukáže převodový poměr
- Validace: obě kola stejný modul; varování pod cca 17 zubů (podřezání); kontrola, že mezera mezi zuby u paty je širší než fréza (výchozí fréza 3 mm, tedy prakticky modul ≥ 3)
- AI příklad: „Udělej dvě kola s převodem 2:1, modul 4, tloušťka 12 mm, díry 8 mm.“

## Další prvky (po MVP)

- Vačka zadaná popisem pohybu (zdvih, průběh)
- Páka, klika, čep, rámeček automatu
- Otvory, obdélníkové výřezy, kapsy, gravírování textu
- Později: reliéf z šedotónové mapy hloubky (kulová fréza), V-carving

## Modul: ornamenty a reliéfy

Ornamenty se neopakují jako razítko: generují se procedurálně podle společných pravidel a každý kus má přirozené náhodné odchylky, jako v přírodě nebo u ruční řezby.

- **2D kreslení:** čáry, oblouky, Bézierovy křivky, zrcadlení
- **Procedurální generátor:** rostlinné motivy (úponky, lístky, kvítky) třeba přes L-systémy; pravidla určují styl, náhoda mění velikost, natočení, zakřivení a hustotu prvků
- **Žádné přesné opakování:** po délce lišty se motiv obměňuje, ne kopíruje; volitelně jen „podobné“ opakování s nastavitelnou mírou variace
- **Seed:** každá varianta má číselný seed, takže oblíbenou jde uložit a vyfrézovat znovu stejně; tlačítko „jiná varianta“
- **Ovládání chatem:** např. „úponek s lístky na lištu 400×40 mm, hustší uprostřed, víc divoký“
- **Výstup:** V-carving kuželovou frézou podél křivek, nebo 3D reliéf ze šedotónové mapy hloubky (hrubování + dokončení kulovou frézou)
- **Import:** SVG a obrázky jako podklad
- Reliéfní pásky na 3 osách se frézují naplocho a lepí na sloupky; 4. osa případně později

### Ovládání: jednoduché, složitost uvnitř

Generátor napodobuje přírodu: pevná pravidla (zlatý úhel asi 137,5°, Fibonacciho řada, fraktální soběpodobné větvení) a variace řízené „prostředím“ (motiv vyplňuje volné místo, uhýbá okrajům), ne čistou náhodou.

- **Základní režim:** volba stylu (úponek, kapradí, kvítky…) a dva posuvníky, hustota a divokost; všechno ostatní má dobře zvolené výchozí hodnoty, takže hezký výsledek je hned bez učení
- **Pokročilé:** rozbalovací sekce „Pokročilé“ ukáže všechny vnitřní parametry (úhel větvení, hloubka fraktálu, míra vlivu prostředí, rozptyl velikostí…) s popisem, co dělají, a tlačítkem „vrátit výchozí“
- **Chat** funguje v obou režimech, např. „víc lístků vpravo“

## Modul: reliéf z fotky

Z obyčejné fotky (např. mazlíček pro víko urny, hlava zvířete) vznikne 3D reliéf frézovaný kulovou frézou.

1. **Import fotky** a ořez na oblast motivu
2. **Odstranění pozadí** (AI segmentace, ruční doladění štětcem)
3. **Odhad hloubky** lokálním AI modelem (např. Depth Anything) → šedotónová mapa hloubky
4. **Úpravy mapy:** vyhlazení, kontrast, maximální výška reliéfu v mm, náběh k okraji do roviny, zvýraznění detailů (srst, oči)
5. **Umístění** na polotovar (víko, panel, pásek), velikost a natočení
6. **3D náhled** reliéfu ve viewportu, natáčení a osvětlení z boku pro kontrolu dojmu
7. **CAM:** hrubování válcovou frézou, dokončení kulovou frézou (nastavitelný krok), výstup G-code

Výchozí hodnoty nastavené na dřevo a víko urny; pokročilé parametry v rozbalovací sekci. Ovládání i chatem, např. „vyšší reliéf, víc zvýrazni oči“.

## Stroj a vnitřní nastavení

- **Pracovní rozsah:** X asi 800 mm, Y asi 400 mm, Z asi 100–150 mm (přesné hodnoty doplnit); konfigurovatelné v profilu stroje, validátor hlídá, že dráhy nevyjedou mimo
- **Profil stroje:** max. rychlosti a zrychlení, bezpečná výška Z pro přejezdy, nulový bod obrobku (G54), jednotky mm
- **Řezné podmínky:** otáčky, posuv, hloubka a šířka záběru podle materiálu a nástroje; výchozí knihovna pro dřevo (měkké, tvrdé, překližka), editovatelná
- **Můstky (tabs):** automaticky u vyřezávaných dílů (kola, páky), nastavitelný počet a rozměr, aby se díl na konci neutrhl
- **Oboustranné obrábění:** otočení dílu podle vodicích kolíků (otvory v polotovaru i podložce), pro postavičky automatů a oboustranné reliéfy
- **Simulace úběru materiálu:** náhled obrobku po frézování ve 3D, kontrola zbytkového materiálu
- **Lokální AI modely** (odhad hloubky, segmentace): běh na CPU i GPU, model se stáhne při prvním použití; požadavky na hardware uvést v README

### Ověřené hodnoty z mého stroje

- Posuv max. 1000 mm/min je tvrdý limit stroje (vlastní stavba, krokové motory a jejich ovladače; nad tím motory ztrácejí kroky). Platí i pro rychloposuvy G0; validátor nikdy nevygeneruje vyšší hodnotu
- Běžně 800; průřez měkkého dřeva 350–400; dub a jasan ještě pomaleji (výchozí např. 250, doladit)
- Vřeteno bez řízení otáček z programu: vždy naplno; G-code ale na začátku vždy obsahuje roztočení vřetena (M3), prodlevu (G4, výchozí několik sekund) a teprve pak řez; na konci M5
- Řezné podmínky v aplikaci proto pracují hlavně s posuvem a hloubkou záběru, otáčky jsou konstantní

### Budoucí rozšíření (neimplementovat teď)

Později možná 4. rotační osa nebo laser na jiném stroji. Teď se nic z toho nedělá, jen: profil stroje a post-processor nemají natvrdo zadrátované 3 osy a ornamenty i reliéfy vznikají jako 2D/heightmap data nezávislá na tvaru polotovaru, aby je šlo později obtočit kolem válce.

### Kvalita povrchu (výchozí chování)

Cílem jsou co nejhezčí hrany bez dobrušování.

- Kružnice a oblouky vždy jako G2/G3, nikdy jako řetěz krátkých úseček
- Obrysy a díry: hrubování s přídavkem (výchozí 0,3 mm), pak dokončovací průchod v plné hloubce, pomaleji a sousledně
- Volitelný „jiskrový“ průchod (stejná dráha znovu bez přídavku)
- Plynulé najetí na obrys po oblouku, ne kolmo, aby nezůstala stopa
- Rozumná hloubka záběru podle průměru frézy, aby se fréza neohýbala
- Nastavení G64 P (tolerance plynulosti) v hlavičce programu
- Poznámka do README: zkontrolovat kompenzaci vůle (BACKLASH) v konfiguraci LinuxCNC

## Nástroje a stroj

- Tabulka nástrojů v aplikaci (průměr, typ: válcová, kulová, kuželová, délka břitu), výchozí válcová fréza 3 mm
- Výstup .ngc pro LinuxCNC
- Ověření G-code přes LinuxCNC interpret rs274 (pokud je k dispozici), kontrola mezí os
- Později přímé odeslání do stroje přes Python modul linuxcnc

## Pořadí prací

1. Model projektu, příkazy, undo/redo, uložení do JSON
2. Okno PySide6 se 3D náhledem a modulem ozubeného kola (parametry z inspektoru)
3. Soukolí a validátor
4. 2.5D CAM a export G-code
5. Chat s AI přes Agent SDK nad stejnými příkazy
6. Další prvky (vačky, páky, výřezy)

## Požadavky na kód

- Čistě oddělené vrstvy: model, geometrie, CAM, GUI, AI
- Testy pro geometrii kol (osová vzdálenost, počet zubů) a pro generování G-code
- README s instalací a spuštěním
