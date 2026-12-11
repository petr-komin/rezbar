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
.venv/bin/rezbar --install-desktop  # spouštěč s ikonou do menu (~/.local/share/applications)
```

Okno má vlastní ikonu (`rezbar/gui/icons/rezbar.svg`). Spouštěč z `--install-desktop` panel spáruje
s běžícím oknem, takže se ikona ukáže i u připnuté aplikace.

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
| Lišta | nový / otevřít / uložit, zpět / znovu, přidání prvků, pohledy (shora, zepředu, izometrie), **Sestava** (soukolí v záběru), **Dráhy** (dráhy nástroje), **Stroj** (rozsah stroje a jeho nula), **Kóty**, export STEP / STL / DXF, **Generovat G-code** |

V náhledu je podobně jako v LinuxCNC AXIS:

- **nula obrobku G54** – osový kříž X (červená), Y (zelená), Z (modrá) tam, kde je zvolená nula (viz níže);
- **pracovní rozsah stroje** (šedomodrý kvádr) a při zadaném `work_offset` i **nula stroje (G53)**;
- **kóty obálky** (žlutě) – min, max (v souřadnicích G54) a délka v X, Y, Z. Se zapnutými drahami jde o obálku programu (X/Y z řezů, Z včetně přejezdové výšky), jinak obálku polotovaru a dílů.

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
- 3D náhled ukazuje kola **tak, jak je fréza skutečně vyrobí**: ostré vnitřní rohy
  v patě zubu nahradí zaoblení o poloměru frézy (uzavření obrysu kruhem frézy).
  Dráhy, DXF a STEP vycházejí z návrhu; dráha středu frézy je pro oba tvary stejná.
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

**Nula obrobku (G54)** se nastavuje ručně na stroji. V inspektoru (bez výběru
prvku) se v sekci „Nula obrobku“ volí, kde na polotovaru bude:

- mřížka 3×3 (pohled shora, přední hrana dole): rohy, středy hran, střed;
- Z0 = horní plocha, nebo spodní plocha (stůl / obětní deska);
- „Nulu hledám dotykem boku frézy na hranu“: osa frézy pak stojí o poloměr frézy
  vedle hrany a program to započítá. Bez zaškrtnutí je nula přímo na hraně
  (dotykový hrot, hledač hran).

Dráhy se počítají v souřadnicích návrhu, G-code se posune k vybrané nule.
Náhled ukazuje osový kříž G54 na tomto místě a kóty počítá od něj. Výchozí je
levý přední roh a horní plocha. Řeže se 0,3 mm pod spodní plochu polotovaru
(nastavitelný prořez), takže je potřeba obětní podložka.

### Limity stroje

- **Max. posuv 900 mm/min je tvrdý limit** (krokové motory nad ním ztrácejí kroky).
  Platí i pro přejezdy: aplikace **nepoužívá G0**, přejezdy píše jako `G1 F800`.
  Každý posuv se ořízne na limit. Kontrola G-code navíc odmítne jakékoli G0
  nebo F nad limitem.
- Doporučení: v INI LinuxCNC nastavte i `MAX_VELOCITY` / `MAX_LINEAR_VELOCITY`
  na 15 mm/s (= 900 mm/min), aby limit hlídal i stroj (např. při ručním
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

- rozsah X 800 / Y 400 / Z 120 mm;
- `work_offset` – poloha G54 ve strojních souřadnicích. Výchozí `null` = neznámá
  (nula se nastavuje ručně podle upnutí): kontroluje se jen, že se program celým
  rozměrem vejde do zdvihu os, a náhled přiloží rozsah stroje k levému přednímu
  rohu polotovaru. Když ji zadáte (`{"X": 120, "Y": 50, "Z": -35}`), kontroluje
  se poloha drah vůči strojním souřadnicím a náhled ukáže i nulu stroje G53;
- bezpečná výška 10 mm, prodleva vřetena 5 s;
- nástroje T1 válcová 3 mm (břit 15 mm), T2 válcová 6 mm, T3 kulová 3 mm, T4 V 60°.

Přepsat je jde souborem `~/.config/rezbar/machine.json`, který má stejnou
strukturu jako `MachineConfig.to_dict()`. Osy jsou v profilu seznam, takže
post-processor nemá natvrdo zadrátované 3 osy.

**Doplnit podle stroje:** přesné rozsahy os a skutečnou délku břitu
frézy. Validátor hlídá, aby hloubka řezu nepřesáhla délku břitu.

### Kontrola G-code

Po vygenerování se program zkontroluje:

- žádné G0, žádný posuv nad limitem;
- konzistence oblouků (stejný poloměr na začátku i na konci);
- dráhy nevyjedou mimo rozsah os (nebo se aspoň vejdou do zdvihu, když poloha G54 na stroji není zadaná).

Pokud je nainstalovaný interpret LinuxCNC `rs274`, spustí se navíc.

### Kompenzace vůle

Kvalita hran hodně závisí na vůli ve šroubech a převodech. Zkontrolujte a
nastavte `BACKLASH` (případně kompenzační tabulku) v INI konfiguraci LinuxCNC
pro každou osu.

## Spoje a kruhy (převzato ze zubok-online)

Tlačítko **Spoje a kruhy** otevře okno se samostatnými programy, které nesouvisí
s polotovarem projektu:

| Záložka | Co vznikne |
|---|---|
| Prstový spoj | box joint – dva programy `název_a.ngc` a `název_b.ngc` (prkno B posunuté o jeden zub). Prkno stojí čelem nahoru, X podél šířky, Y přes tloušťku, Z0 = čelo. Drvení (na stěnu): kladné = těsnější spoj. Vedle G-code uloží `název.yml` s parametry; načte i `.yml` ze zubok-online |
| Válec | kruhová drážka kolem válce, oběh G2 |
| Díra | kruhová drážka uvnitř, vnější stěna je hotová díra, špunt je odpad, oběh G3 |

Prstový spoj má tři metody. Dvě nové frézují několik stejných prkének
přitisknutých k sobě (výchozí 2) a drážka jde v Y přes všechna. Hloubka zubu =
tloušťka prkna + přesah (0,5 mm se po slepení zabrousí). Do hloubky se sjíždí
vždy mimo materiál a místo průměru frézy jde zadat změřenou šířku zkušební
drážky (zahrnuje házení kleštiny).

- **hrubování pásy + dokončení** (záložka Prstový spoj, výchozí) – hrubování
  pásy po vrstvách s přídavkem na stěnách;
- **trochoida** (záložka Prstový spoj – trochoida) – hrubování celou délkou
  břitu: fréza jde na plnou hloubku (nebo pár vrstev) a drážku ukusuje
  smyčkami G3 s malým bočním záběrem. Opotřebí celý břit místo špičky a je
  nejrychlejší. Potřebuje drážku aspoň zhruba 1,5× širší než fréza;
- **zubok-online** – původní dráha (přepínač v první záložce).

Vylamování hran bez obětního dřívka: hrubování jde z přední i zadní plochy ke
středu a z plochy se vyjíždí jen vlastní vyfrézovanou stopou. Stěny se pak
dokončí každá jedním tahem sousledně (při M3 uvnitř drážky proti směru hodin:
pravá +Y, levá −Y). Tam, kde fréza z prkna vyjíždí, tlačí břit hranu zubu
dovnitř do dřeva. Původní zubok-online jezdil stěny opačně (nesousledně) a na
výjezdu hranu vytrhával ven.

Původní dráhy jsou bod po bodu stejné jako v zubok-online (hlídá to test
`tests/test_joints.py` proti výstupu původní JS verze). G-code ale vypisuje
post-processor rezbaru: bez G0, posuv nejvýš 900 mm/min, prodleva po M3.

Nula se volí stejnou mřížkou jako v projektu. Prstový spoj má výchozí nulu jako
zubok: levý přední roh dotykem frézy. Válec a díra mají výchozí nulu ve středu.
Při nule v rohu nebo na hraně se zadá vzdálenost středu od těch hran, a když se
nula hledá dotykem frézy, program přičte poloměr frézy. Parametry se pamatují
v `~/.config/rezbar/joints.json`.

## Reliéf z fotky

Tlačítko **Reliéf z fotky** otevře samostatné okno. Postup v něm jde shora dolů:

1. **Fotka** – JPG/PNG/WebP, stačí ji přetáhnout do okna (z Dolphinu, prohlížeče…)
   nebo vložit ze schránky Ctrl+V; volitelný ořez na motiv. Může to být i hotová mapa hloubky
   (šedotónový obrázek, světlé = vysoko) – pak model „Bez AI“.
2. **Pozadí a hloubka** – odstranění pozadí (IS-Net / BiRefNet přes rembg, průhlednost
   z PNG, elipsa, nebo nic) a odhad hloubky lokálním modelem. Pomalé kroky běží ve
   vlákně a výsledek se uloží do `~/.cache/rezbar/relief`, podruhé je hned.
3. **Tvar reliéfu** – výška v mm, zploštění velkého tvaru proti detailu (basreliéf),
   zvýraznění detailu, gama, vyhlazení, náběh k okraji do roviny pozadí.
4. **Polotovar a umístění** – rozměry, šířka reliéfu, střed, natočení, okraj, tvar
   oblasti (obdélník / elipsa), rozlišení mřížky.
5. **Frézy a dráhy** – hrubování válcovou frézou po vrstvách s přídavkem, dokončení
   kulovou frézou v řádcích (volitelně i křížem). Souhrn ukáže doby a výšku hřebínku.
6. **Nula** – volba jako jinde; XY se nastaví jednou první frézou, po výměně frézy
   se znovu dotkne jen Z na neobrobené horní ploše.

Vzniknou dva programy `*_1_hrubovani.ngc` a `*_2_dokonceni.ngc`. Náhled ukazuje
požadovaný povrch nebo simulaci po frézování a umí nízké boční světlo s volbou směru.

Dráhy stojí na „dráze hrotu“ (drop cutter): pro každý bod mřížky nejnižší výška hrotu,
při které tvar frézy nikde nezasáhne pod povrch. Kulová fréza proto nepodřezává svahy,
strmé úseky jedou jako schod a hrubování nechá přídavek i na bocích (ověřeno testy).

**Modely hloubky** (vyměnitelné, `rezbar/relief/depth.py`; vzdálená služba se doplní
dalším backendem se stejným rozhraním):

| model | čas na CPU | stažení | licence |
|---|---|---|---|
| Depth Anything V2 Large (výchozí) | 1–2 min | 1,3 GB | CC BY-NC 4.0 (nekomerční) |
| Marigold v1.1 (5 odhadů × 4 kroky) | ~6 min | 2,6 GB | OpenRAIL++ |
| Depth Anything V2 Base | ~10 s | 0,4 GB | CC BY-NC 4.0 |
| Depth Anything V2 Small | ~5 s | 0,1 GB | Apache 2.0 |
| Bez AI (jas = výška) | hned | – | – |

Instalace AI části (jen CPU, bez obřích CUDA balíčků):

```bash
.venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install -e '.[ai]'
```

Modely se stahují při prvním použití (všechny dohromady asi 5 GB; odstranění pozadí
IS-Net ~1 min, BiRefNet ~7 min na CPU). Kam, určuje
`~/.config/rezbar/paths.json` (nebo proměnná `REZBAR_MODELS`), třeba na větší disk:

```json
{"models": "/srv/home/uzivatel/ai-modely"}
```

Bez nastavení jdou do `~/.cache/huggingface` a `~/.u2net`. Stačí běžný procesor
a 8 GB RAM; GPU není potřeba.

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
- chat s AI přes Agent SDK;
- spoje a kruhy (zubok), reliéf z fotky s lokálními modely hloubky.

**Další kroky:**

- vačka zadaná popisem pohybu, klika, čep, rámeček automatu, gravírování textu;
- ornamenty: procedurální generátor (L-systémy, zlatý úhel, seed, „jiná varianta“), V-carving;
- reliéf z fotky: ruční doladění masky štětcem, zvýraznění vybraných míst (oči);
- oboustranné obrábění podle kolíků, simulace úběru materiálu, více nástrojů v jednom programu;
- odeslání do stroje přes Python modul `linuxcnc`.

Ornamenty a reliéfy budou vznikat jako 2D/heightmap data nezávislá na tvaru
polotovaru, aby je šlo později obtočit kolem válce (4. osa).

## Licence

GNU General Public License v3.0 nebo novější – viz soubor [LICENSE](LICENSE).
