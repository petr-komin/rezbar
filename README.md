# rezbar – AI CNC nástroj pro 3osou frézu s LinuxCNC

Desktopová aplikace v Pythonu na návrh dílů pro 3osou CNC frézu. Díl se navrhuje
klikáním v GUI nebo příkazy v chatu s AI. Výsledek je vidět ve 3D náhledu
a aplikace z něj vygeneruje G-code (`.ngc`) pro LinuxCNC.

První verze (MVP) je zaměřená na **ozubená kola a ploché díly pro dřevěné automaty**.

## Instalace

Je potřeba Python 3.11 nebo novější (testováno na 3.13 / Debian 13).

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

CadQuery (OCP), VTK a Qt dohromady zaberou zhruba 2 GB.

### AI chat

Chat používá **Claude Agent SDK**, které spouští Claude Code CLI. Proto musí být
nainstalovaný příkaz `claude` a musíte být přihlášení (`claude` → `/login`),
nebo musí být nastavená proměnná `ANTHROPIC_API_KEY`. Bez toho funguje celá
aplikace kromě chatu.

AI má k dispozici jen příkazy modelu (přidat/změnit/přesunout/smazat prvek,
polotovar, nastavení CAM, undo/redo, validace). Nemá přístup k souborům ani
k shellu a nikdy negeneruje G-code ani geometrii, jen volá příkazy s parametry.
Použitý model: `claude-opus-5-5` (konstanta `MODEL` v `rezbar/ai/agent.py`).

## Spuštění

```bash
.venv/bin/rezbar               # nebo: .venv/bin/python -m rezbar
.venv/bin/rezbar projekt.json  # otevře uložený projekt
```

Testy:

```bash
.venv/bin/python -m pytest
```

## Ovládání

| Oblast | Co tam je |
|---|---|
| Uprostřed | 3D náhled: levé tlačítko = otáčení, kolečko = zoom, prostřední / Shift+levé = posun; klik na díl ho vybere |
| Vlevo | Strom prvků (polotovar a díly) |
| Vpravo nahoře | Inspektor parametrů vybraného prvku; bez výběru polotovar a nastavení obrábění. Sekce „Pokročilé“ má tlačítko „Vrátit výchozí“ |
| Vpravo dole | Chat s AI; vybraný prvek se posílá jako kontext („zvětši tohle kolo o 4 zuby“) |
| Dole | Kontrola vyrobitelnosti (klik na řádek vybere prvek) |
| Lišta | nový / otevřít / uložit, zpět / znovu, přidání prvků, pohledy (shora, zepředu, izometrie), **Sestava** (soukolí v záběru), **Dráhy** (dráhy nástroje), export STEP / STL / DXF, **Generovat G-code** |

### Soukolí

„+ Soukolí“ (nebo v chatu „Udělej dvě kola s převodem 2:1, modul 4, tloušťka
12 mm, díry 8 mm.“) vytvoří dvě kola se společným modulem. Dialog ukáže osovou
vzdálenost m·(z1+z2)/2 a převodový poměr.

- **Rozložení pro frézování** (výchozí pohled): kola leží vedle sebe na polotovaru.
  Podle něj se generuje G-code.
- **Sestava** (tlačítko na liště): druhé kolo je na osové vzdálenosti od prvního
  ve směru „Směr od partnera“ a natočené tak, aby zuby zapadly do mezer.
  Když změníte počet zubů, partner se posune na novou osovou vzdálenost.

## Architektura

Vrstvy jsou čistě oddělené:

```
rezbar/
  model/      projekt (polotovar + prvky), typy prvků s popisem parametrů,
              příkazy a historie undo/redo, JSON
  geometry/   evolventa (gear.py), 2D úsečky a oblouky + prokládání oblouky (geom2d.py),
              umístěná 2D geometrie prvků (shapes.py), CadQuery tělesa a exporty (solid.py)
  validate/   kontrola vyrobitelnosti
  cam/        profil stroje, nástroje a materiály (machine.py), dráhy (toolpath.py),
              post-processor LinuxCNC a kontrola G-code (gcode.py)
  ai/         nástroje pro AI nad příkazy (tools.py), sezení Agent SDK (agent.py)
  gui/        PySide6: hlavní okno, 3D náhled (pyvista), inspektor, chat
```

- Každá změna modelu je **příkaz** (`AddFeature`, `UpdateParams`, `MoveFeature`,
  `DeleteFeature`, `SetStock`, `SetCam`, `CreateGearPair`). GUI i AI volají
  stejné příkazy. Před každým příkazem se uloží snímek projektu, takže undo je
  vždy přesné.
- Geometrie se z modelu staví deterministicky. Hrany zůstávají přesné oblouky:
  obrysy (evolventy, ekvidistanty) se prokládají úsečkami a oblouky v toleranci
  0,003–0,005 mm.
- Nástroje AI běží ve vlákně agenta, ale samotný příkaz se provede v hlavním
  vlákně Qt.

## CAM a G-code

Pořadí operací: díry → kapsy a výřezy → vnější obrysy dílů (díl drží v polotovaru
co nejdéle).

| Operace | Postup |
|---|---|
| Vnější obrys | ekvidistanta o poloměr frézy, hrubování po vrstvách s přídavkem (výchozí 0,3 mm), dokončení v plné hloubce pomaleji (80 % posuvu), sousledně (CW), volitelně jiskrový průchod |
| Díry > 1,1 × Ø frézy | hrubování šroubovicí G3, dokončení kružnicí G3 |
| Díry ≈ Ø frézy | vrtání s výplachem (peck) |
| Kapsy | soustředné ekvidistanty od středu ven, dokončení stěn |
| Můstky | automaticky u vyřezávaných dílů, počet podle obvodu (nebo nastavený), šířka 4 mm, výška 1,5 mm |
| Najetí / odjetí | tangenciálně po čtvrtkruhu, z volné strany |

Kružnice a oblouky jsou vždy G2/G3 (I, J inkrementálně), nikdy řetěz úseček.

**Hlavička programu:** `G21 G90 G17 G94 G40 G49 G54 G91.1`, `G64 P0.02`, `M3`,
prodleva `G4 P5` a teprve potom řez. Na konci `M5 M2`.

**Nula obrobku (G54):** levý přední roh polotovaru, Z0 = horní plocha. Řeže se
0,3 mm pod spodní plochu polotovaru (nastavitelný prořez), takže je potřeba
obětní podložka.

### Limity stroje

- **Max. posuv 1000 mm/min je tvrdý limit** (krokové motory nad ním ztrácejí kroky).
  Platí i pro přejezdy: aplikace **nepoužívá G0**, přejezdy píše jako `G1 F800`.
  Každý posuv se ořízne na limit. Kontrola G-code navíc odmítne jakékoli G0
  nebo F nad limitem.
- Doporučení: v INI LinuxCNC nastavte i `MAX_VELOCITY` / `MAX_LINEAR_VELOCITY`
  na 16,67 mm/s (= 1000 mm/min), aby limit hlídal i stroj (např. při ručním
  rychloposuvu).
- Vřeteno nemá řízení otáček: jede vždy naplno, `S` v `M3` je jen informativní.
  Řezné podmínky proto pracují s posuvem a hloubkou záběru.

| Materiál | Posuv | Zanoření | Hloubka záběru |
|---|---|---|---|
| Měkké dřevo | 375 mm/min | 150 mm/min | 0,5 × Ø frézy |
| Překližka | 350 mm/min | 120 mm/min | 0,4 × Ø frézy |
| Tvrdé dřevo (dub, jasan) | 250 mm/min | 100 mm/min | 0,3 × Ø frézy |

### Profil stroje a nástroje

Výchozí hodnoty jsou v `rezbar/cam/machine.py`:

- rozsah X 800 / Y 400 / Z 120 mm, poloha nuly G54 ve strojních souřadnicích;
- bezpečná výška 10 mm, prodleva vřetena 5 s;
- nástroje T1 válcová 3 mm (břit 15 mm), T2 válcová 6 mm, T3 kulová 3 mm, T4 V 60°.

Přepsat je jde souborem `~/.config/rezbar/machine.json`, který má stejnou
strukturu jako `MachineConfig.to_dict()`. Osy jsou v profilu seznam, takže
post-processor nemá natvrdo zadrátované 3 osy.

**Doplnit podle stroje:** přesné rozsahy os, polohu G54 a skutečnou délku břitu
frézy. Validátor hlídá, aby hloubka řezu nepřesáhla délku břitu.

### Kontrola G-code

Po vygenerování se program zkontroluje:

- žádné G0, žádný posuv nad limitem;
- konzistence oblouků (stejný poloměr na začátku i na konci);
- dráhy nevyjedou mimo rozsah os.

Pokud je nainstalovaný interpret LinuxCNC `rs274`, spustí se navíc.

### Kompenzace vůle

Kvalita hran hodně závisí na vůli ve šroubech a převodech. Zkontrolujte a
nastavte `BACKLASH` (případně kompenzační tabulku) v INI konfiguraci LinuxCNC
pro každou osu.

## Validátor

Validátor hlídá:

- **Kola:** stejný modul a úhel záběru v soukolí; varování pod mezí podřezání
  (~17 zubů při 20°); **mezera u paty zubu musí být širší než fréza** (pro frézu
  Ø3 mm prakticky modul ≥ 3); velikost díry; odlehčovací otvory (min. stěna 2 mm).
- **Ostatní prvky:** díry a kapsy menší než fréza, vnitřní rohy menší než poloměr
  frézy, kapsy hlubší než polotovar nebo břit.
- **Rozmístění:** díly mimo polotovar nebo moc u okraje, díly příliš blízko sebe,
  polotovar větší než pracovní rozsah, hloubka řezu větší než délka břitu,
  posuvy nad limitem.

## Stav a plán

**Hotovo (MVP, kroky 1–5 zadání):**

- model projektu, příkazy, undo/redo, JSON;
- okno PySide6 se 3D náhledem;
- ozubené kolo (evolventa, díra, odlehčovací otvory), soukolí;
- díra, kapsa, deska (páka / rámeček);
- validátor;
- 2.5D CAM (obrys s kompenzací, kapsa, vrtání, můstky, najetí po oblouku, dokončení, jiskrový průchod) a G-code;
- export STEP / STL / DXF;
- chat s AI přes Agent SDK.

**Další kroky:**

- vačka zadaná popisem pohybu, klika, čep, rámeček automatu, gravírování textu;
- ornamenty: procedurální generátor (L-systémy, zlatý úhel, seed, „jiná varianta“), V-carving;
- reliéf z fotky: segmentace, odhad hloubky (Depth Anything), heightmapa, hrubování + kulová fréza;
- oboustranné obrábění podle kolíků, simulace úběru materiálu, více nástrojů v jednom programu;
- odeslání do stroje přes Python modul `linuxcnc`.

Pro lokální AI modely (reliéf z fotky) budou platit tyto požadavky: běh na CPU
(pomaleji) i GPU (CUDA), model se stáhne při prvním použití (stovky MB).
Konkrétní hardwarové nároky se doplní s implementací.

Ornamenty a reliéfy budou vznikat jako 2D/heightmap data nezávislá na tvaru
polotovaru, aby je šlo později obtočit kolem válce (4. osa).
