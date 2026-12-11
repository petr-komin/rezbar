"""Zubok – prstový spoj (box joint). Port generátoru ze zubok-online (client/src/core/zubok.js).

Dráha frézy je stejná jako v originále (ověřeno testem proti JS verzi), G-code ale
vypisuje post-processor rezbaru: žádné G0, posuv oříznutý na limit stroje, prodleva
po M3, hlavička pro LinuxCNC.

UPNUTÍ A NULA
─────────────
Prkno stojí čelem nahoru. X jde podél šířky prkna, Y přes jeho tloušťku, Z do
hloubky zubu. Nula se hledá dotykem frézy: fréza se ručně dojede na roh prkna,
takže materiál začíná o poloměr frézy dál (X = r, Y = r), Z0 = čelo prkna.

Prkno A má drážky od X0, prkno B je posunuté o šířku jednoho zubu – do sebe zapadnou.
Drvení: kladné = drážka užší, těsnější spoj; záporné = volnější (na každou stěnu).

DVĚ DRÁHY
─────────
- zubok-online (původní): obrys drážky a zbytek průjezdy, malé kroky do hloubky.
- hrubování + dokončení (výchozí): hrubování středem drážky po vrstvách s přídavkem
  na stěnách, pak každá stěna zvlášť na plnou hloubku sousledně (při M3 uvnitř drážky
  proti směru hodin: pravá stěna +Y, levá −Y – stejně jako kapsy a díry v rezbaru),
  volitelně jízda naprázdno a dokončení ze dvou stran do středu, aby fréza do dřeva
  vždy vjížděla z plochy prkna a nevylamovala hranu. Do hloubky se sjíždí vždy mimo
  materiál (před/za prknem), drážka je v Y průchozí. Průměr frézy se bere změřený ze
  zkušební drážky (efektivní šířka řezu), pokud je zadaný.
- trochoida (vlastní záložka): hrubování celou délkou břitu – fréza jde na plnou hloubku
  (nebo pár vrstev) a drážku ukusuje smyčkami G3 s malým bočním záběrem, místo aby
  špičkou vnořovala po milimetrech. Dokončení stěn je stejné jako u předchozí metody.

Původní dráha zubok-online jela stěny levá +Y, pravá −Y, tj. při M3 nesousledně.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..cam.machine import MachineConfig, Tool
from ..cam.toolpath import Move, Operation, Toolpath
from ..cam.zero import WorkZero, describe, shift_toolpath, zero_point
from ..model.features import ParamSpec

SAFE_Z = 4.0  # bezpečná výška nad čelem prkna (mm), stejně jako v zubok-online
EPS = 1e-9

PARAMS = [
    ParamSpec("tloustka_prkna", "Tloušťka prkna", "float", 12, 0.1, 500, "mm", "Tloušťka frézovaného materiálu"),
    ParamSpec("sirka_prkna", "Šířka prkna", "float", 28, 1, 2000, "mm", "Celková šířka, z níž se počítá šířka zubu"),
    ParamSpec("pocet_zubu", "Počet zubů", "int", 6, 1, 500, "", "Zuby a mezery dohromady"),
    ParamSpec("hloubka_zubu", "Hloubka zubu", "float", 5, 0.1, 200, "mm",
              "Jak hluboko frézuje zub – obvykle tloušťka protikusu (jen původní dráha; nová bere "
              "tloušťku prkna + přesah)"),
    ParamSpec("freza", "Průměr frézy", "float", 4, 0.1, 100, "mm", "Průměr válcové frézy"),
    ParamSpec("krok_vnoreni", "Krok vnoření", "float", 1, 0.01, 50, "mm", "Hloubka záběru na jeden průjezd"),
    ParamSpec("drveni", "Drvení", "float", 0, -1, 1, "mm",
              "Kladná hodnota = drážka užší (těsnější spoj), záporná = drážka širší (volnější spoj)"),
    ParamSpec("posuv", "Rychlost posuvu", "float", 300, 1, 900, "mm/min",
              "Posuv frézy u původní dráhy zubok-online; stroj má limit 900"),
    # nová dráha: hrubování + dokončení stěn
    ParamSpec("nova_draha", "Hrubování + dokončení stěn", "bool", True, help=
              "Zapnuto: hrubování středem s přídavkem a dokončení každé stěny na plnou hloubku – rovné stěny "
              "i při průhybu frézy. Vypnuto: původní dráha ze zubok-online."),
    ParamSpec("prken", "Prkének k sobě", "int", 2, 1, 10, "",
              "Kolik stejných prkének je přitisknutých k sobě a frézuje se najednou – drážka jde v Y přes všechna"),
    ParamSpec("presah_zubu", "Přesah zubu", "float", 0.5, 0, 10, "mm",
              "Hloubka zubu = tloušťka prkna + přesah; přesah se po slepení zabrousí"),
    ParamSpec("sirka_rezu", "Změřená šířka řezu", "float", 0, 0, 100, "mm",
              "Šířka zkušební drážky vyfrézované touto frézou jedním průjezdem (posuvkou). Používá se místo "
              "průměru frézy – zahrnuje házení kleštiny. 0 = jako průměr frézy."),
    ParamSpec("brity", "Počet břitů", "int", 2, 1, 4, "", "Kolik břitů má fréza – pro výpočet třísky"),
    ParamSpec("vylozeni", "Vyložení frézy", "float", 20, 1, 100, "mm",
              "Jak daleko čouhá fréza z kleštiny – jen pro odhad průhybu"),
    ParamSpec("otacky", "Otáčky vřetena", "float", 0, 0, 60000, "ot/min",
              "Jen pro výpočet třísky (vřeteno se neřídí). 0 = podle nastavení stroje."),
    ParamSpec("pridavek", "Přídavek na stěnu", "float", 0.25, 0, 2, "mm",
              "Kolik nechá hrubování na každé stěně pro dokončení"),
    ParamSpec("rozestup", "Boční krok hrubování", "float", 60, 5, 100, "% D", "Rozestup pásů hrubování"),
    ParamSpec("prejezd", "Přejezd za prkno", "float", 3, 0, 50, "mm",
              "Jak daleko před a za prkno vyjede střed frézy; musí být víc než poloměr – tam se sjíždí do hloubky"),
    ParamSpec("kroky_dok", "Kroky dokončení", "int", 1, 1, 10, "",
              "Na kolik kroků do hloubky jet dokončení stěn (1 = celá hloubka najednou, 2–3 pro slabé vřeteno)"),
    ParamSpec("naprazdno", "Jízda naprázdno", "bool", True, help=
              "Dokončení každé stěny projede ještě jednou – dobere, co fréza průhybem nechala"),
    ParamSpec("sousledne", "Dokončení sousledně", "bool", True, help=
              "Zapnuto: stěny sousledně při M3 (pravá +Y, levá −Y) – kde fréza vyjíždí z prkna, tlačí břit "
              "hranu zubu dovnitř. Vypnuto: nesousledně jako původní zubok-online – na výjezdu břit hranu "
              "vytrhává ven (vylamování), fréza se ale odtlačuje od stěny."),
    ParamSpec("dve_strany", "Hrubování ze dvou stran", "bool", True, help=
              "Hrubování jde z přední i ze zadní plochy ke středu – fréza do dřeva jen vjíždí, nikde z plochy "
              "nevyjíždí, takže se hrany zubů nevylamují ani bez obětního dřívka."),
    ParamSpec("dok_dve_strany", "Dokončení ze dvou stran", "bool", False, help=
              "Dokončení stěn také ze dvou stran ke středu. Obvykle netřeba: sousledné dokončení vyjíždí z "
              "plochy tak, že břit hranu tlačí dovnitř. Polovina stěny pak jede nesousledně – fréza se "
              "odtlačí jinak a prkénka mohou vyjít o setiny jinak široká."),
    ParamSpec("posuv_hrub", "Posuv hrubování", "float", 800, 1, 900, "mm/min",
              "Posuv hrubování; boční záběr je jen část průměru, takže snese víc než původní dráha"),
    ParamSpec("posuv_dok", "Posuv dokončení", "float", 600, 1, 900, "mm/min", "Posuv při dokončení stěn"),
    ParamSpec("posuv_zanor", "Posuv do hloubky", "float", 300, 1, 900, "mm/min",
              "Sjezd do hloubky (vždy mimo materiál)"),
]
NEW_ONLY = ("prken", "presah_zubu", "sirka_rezu", "brity", "vylozeni", "otacky", "posuv_hrub", "pridavek", "rozestup", "prejezd", "kroky_dok",
            "naprazdno", "sousledne", "dve_strany", "dok_dve_strany", "posuv_dok", "posuv_zanor")

# trochoida: vlastní záložka – stejné parametry jako nová dráha, místo pásů smyčky celým břitem
_T_EXTRA = [
    ParamSpec("zaber", "Boční záběr smyčky", "float", 1.0, 0.05, 10, "mm",
              "O kolik se každá smyčka posune do materiálu. Menší = menší síla na frézu, delší čas."),
    ParamSpec("vrstvy", "Vrstvy hrubování", "int", 1, 1, 20, "",
              "Na kolik vrstev rozdělit hloubku zubu (1 = celou délkou břitu najednou; 2–3 pro slabé "
              "vřeteno nebo krátký břit)"),
]
_T_SKIP = ("hloubka_zubu", "krok_vnoreni", "posuv", "nova_draha", "rozestup")
PARAMS_T = []
for _sp in PARAMS:
    if _sp.name in _T_SKIP:
        continue
    PARAMS_T.append(_sp)
    if _sp.name == "pridavek":
        PARAMS_T.extend(_T_EXTRA)
ALL_PARAMS = PARAMS + _T_EXTRA
METODY = ("zubok", "pasy", "trochoida")
PRESAH = 0.5  # o kolik se dokončení ze dvou stran překryje přes střed tloušťky (mm)

DEFAULTS = {p.name: p.default for p in PARAMS}  # klíče zubok-online + nová dráha
ALL_DEFAULTS = {p.name: p.default for p in ALL_PARAMS}


@dataclass
class ZubokResult:
    a: Toolpath
    b: Toolpath
    sirka_zubku: float
    board: tuple[float, float, float, float, float, float]  # x0, x1, y0, y1, z0, z1 materiálu
    slots_a: list[tuple[float, float]] = field(default_factory=list)  # vyfrézované drážky v X
    slots_b: list[tuple[float, float]] = field(default_factory=list)


def coerce(params: dict) -> dict:
    out = dict(ALL_DEFAULTS)
    for p in ALL_PARAMS:
        if p.name in params and params[p.name] not in (None, ""):
            out[p.name] = p.coerce(params[p.name])
    return out


def geometry(p: dict) -> tuple[float, float]:
    """(rozsah drážky v Y, hloubka zubu). Nová dráha: prkénka k sobě, hloubka = tloušťka + přesah."""
    if p["nova_draha"]:
        return p["prken"] * p["tloustka_prkna"], p["tloustka_prkna"] + p["presah_zubu"]
    return p["tloustka_prkna"], p["hloubka_zubu"]


def cut_diameter(p: dict) -> float:
    """Průměr pro výpočet drah: změřená šířka řezu (nová dráha), jinak jmenovitý průměr."""
    return p["sirka_rezu"] if p["nova_draha"] and p["sirka_rezu"] > 0 else p["freza"]


def _metoda(p: dict, metoda: str | None) -> str:
    if metoda is None:
        return "pasy" if p["nova_draha"] else "zubok"
    if metoda not in METODY:
        raise ValueError(f"Neznámá metoda {metoda!r}")
    return metoda


K_C = 40.0  # N/mm² měrná řezná síla javoru při tenké třísce (hrubý odhad; měkké dřevo ~ polovina)
E_CARBIDE = 600_000.0  # N/mm² modul pružnosti tvrdokovu


@dataclass
class CutData:
    rpm: float
    fz: float  # posuv na břit (mm)
    hex: float  # největší skutečná tloušťka třísky (mm)
    angle: float  # největší úhel záběru (°)
    ap: float  # hloubka záběru (mm)
    force: float  # odhad největší řezné síly (N)
    deflection: float  # odhad průhybu špičky (mm)
    power: float  # odhad průměrného výkonu v řezu (W)
    advance: float | None = None  # postup trochoidy v Y (mm/min)
    warnings: list[str] = field(default_factory=list)


def _trochoid_engagement(rt: float, r: float, ae: float, x_lo: float, x_hi: float) -> tuple[float, float]:
    """(největší podíl tloušťky třísky vůči fz, největší úhel záběru v °) jedné smyčky.

    Materiál před smyčkou = obálka předchozí smyčky (kružnice rt + r kolem středu posunutého o ae zpět),
    oříznutá stěnami s přídavkem. Zabírají body na náběžné polovině frézy mimo obálku.
    """
    best_h, best_a = 0.0, 0.0
    R_env = rt + r
    for ib in range(72):
        beta = 2 * math.pi * ib / 72
        cx, cy = rt * math.cos(beta), rt * math.sin(beta)
        tx, ty = -math.sin(beta), math.cos(beta)  # G3 – proti směru hodin
        if rt < 1e-6:
            tx, ty = 0.0, 1.0
        n_eng, h = 0, 0.0
        for it in range(360):
            th = 2 * math.pi * it / 360
            ux, uy = math.cos(th), math.sin(th)
            dot = ux * tx + uy * ty
            if dot <= 0:
                continue
            px, py = cx + r * ux, cy + r * uy
            if not (x_lo - 1e-9 <= px <= x_hi + 1e-9):
                continue
            if math.hypot(px, py + ae) > R_env:
                n_eng += 1
                h = max(h, dot)
        best_h, best_a = max(best_h, h), max(best_a, n_eng)
    return best_h, best_a


def cutting_data(params: dict, cfg: MachineConfig, metoda: str = "trochoida") -> CutData:
    """Řezné podmínky hrubování pro výpis v okně: tříska, záběr, síla, průhyb, výkon (odhady)."""
    p = coerce(params)
    p["nova_draha"] = True
    d = cut_diameter(p)
    r = d / 2
    _, H = geometry(p)
    rpm = p["otacky"] or cfg.machine.spindle_rpm
    F = min(p["posuv_hrub"], cfg.machine.max_feed)
    fz = F / (rpm * p["brity"])
    sz = p["sirka_prkna"] / p["pocet_zubu"]
    w = sz - 2 * p["drveni"]
    advance = None
    if metoda == "trochoida":
        ap = H / p["vrstvy"]
        rt = max((w - d - 2 * p["pridavek"]) / 2, 0.0)
        k, angle = _trochoid_engagement(rt, r, p["zaber"], -rt - r, rt + r)
        advance = F * p["zaber"] / (2 * math.pi * rt + p["zaber"]) if rt > 1e-6 else F
        mrr = advance / 60 * (2 * rt + d) * ap  # mm³/s
    else:
        ap = p["krok_vnoreni"]
        k, angle = 1.0, 180.0  # první pás jde plnou šířkou
        mrr = F / 60 * d * ap
    hex_ = fz * k
    # síla: tangenciální na zabírajícím břitu (při úhlu záběru nad 360/z jich zabírá víc)
    teeth = max(1.0, angle / (360.0 / p["brity"]))
    force = K_C * hex_ * ap * teeth
    # průhyb: síla uprostřed záběru, vetknutý nosník s průřezem ~ 0,8 D (drážky břitů)
    L = max(p["vylozeni"], ap)
    a = L - ap / 2
    inertia = math.pi * (0.8 * d) ** 4 / 64
    defl = force * a * a * (3 * L - a) / (6 * E_CARBIDE * inertia)
    power = K_C * mrr / 1000.0  # N/mm² · mm³/s = mW → W
    cd = CutData(rpm, fz, hex_, angle, ap, force, defl, power, advance)
    if hex_ < 0.03:
        tip = ("Větší boční záběr ji tady nezesílí (smyčka je malá, fréza zabírá i čelem)."
               if k > 0.9 else "Pomůže i větší boční záběr.")
        cd.warnings.append(f"Tříska {hex_:.3f} mm je tenká – fréza dřevo spíš tře, javor se může pálit a fréza "
                           f"tupit. Pomůže vyšší posuv hrubování, méně břitů nebo nižší otáčky. {tip}")
    if defl > 0.02:
        cd.warnings.append(f"Odhad průhybu {defl * 1000:.0f} µm – zkraťte vyložení, zmenšete záběr "
                           "nebo přidejte vrstvy.")
    if power > 0.5 * 300:
        cd.warnings.append(f"Odhad výkonu v řezu {power:.0f} W – blízko možností slabšího vřetena.")
    return cd


def check(params: dict, cfg: MachineConfig | None = None, metoda: str | None = None
          ) -> tuple[list[str], list[str]]:
    """(chyby, varování) – co nejde vyjádřit rozsahem jednoho pole."""
    p = coerce(params)
    metoda = _metoda(p, metoda)
    if metoda != "zubok":
        p["nova_draha"] = True
    errors, warnings = [], []
    for spec in ALL_PARAMS:
        v = p[spec.name]
        if spec.min is not None and v < spec.min:
            errors.append(f"{spec.label}: minimum je {spec.min:g}")
        if spec.max is not None and v > spec.max:
            errors.append(f"{spec.label}: maximum je {spec.max:g}")
    sz = p["sirka_prkna"] / p["pocet_zubu"]
    d = cut_diameter(p)
    if sz - d - 2 * max(p["drveni"], 0) < -EPS:
        errors.append(f"Fréza Ø{d:g} se nevejde do mezery široké {sz:.2f} mm (šířka zubu"
                      f"{' minus drvení' if p['drveni'] > 0 else ''}). Použijte menší frézu nebo méně zubů.")
    if p["nova_draha"]:
        if p["prejezd"] <= d / 2 + EPS:
            errors.append(f"Přejezd za prkno {p['prejezd']:g} mm musí být větší než poloměr frézy {d / 2:g} mm – "
                          "jinak se sjíždí do hloubky v materiálu.")
        for k in ("posuv_hrub", "posuv_dok", "posuv_zanor"):
            if cfg is not None and p[k] > cfg.machine.max_feed:
                errors.append(f"{next(x.label for x in PARAMS if x.name == k)} {p[k]:g} překračuje limit stroje.")
        if p["sirka_rezu"] and abs(p["sirka_rezu"] - p["freza"]) > 0.3 * p["freza"]:
            warnings.append(f"Změřená šířka řezu {p['sirka_rezu']:g} mm se hodně liší od průměru frézy "
                            f"{p['freza']:g} mm – zkontrolujte měření.")
        if sz - 2 * max(p["drveni"], 0) - d < 2 * p["pridavek"] - EPS:
            warnings.append("Drážka je jen o málo širší než fréza – přídavek na stěny se zmenší.")
    if cfg is not None:
        m = cfg.machine
        if p["posuv"] > m.max_feed:
            errors.append(f"Posuv {p['posuv']:g} překračuje limit stroje {m.max_feed:g} mm/min.")
    if metoda == "trochoida":
        H = geometry(p)[1] / p["vrstvy"]
        if H > 3.5 * d:
            warnings.append(f"Vrstva hrubování {H:.1f} mm je víc než 3,5× průměr frézy – ověřte délku břitu, "
                            "případně přidejte vrstvy.")
        w = sz - 2 * p["drveni"]  # vnitřní drážka
        rt = (w - d - 2 * p["pridavek"]) / 2  # poloměr smyčky
        if rt < 0.1 * d and H > d + EPS:
            errors.append(f"Drážka {w:.2f} mm je pro trochoidu frézou Ø{d:g} úzká – smyčka by měla poloměr "
                          f"{max(rt, 0):.2f} mm a fréza by šla plnou šířkou {H:.1f} mm hluboko. Použijte menší "
                          f"frézu (do ~{w / 1.5:.1f} mm), metodu pásy, nebo vrstvy nejvýš po {d:g} mm.")
        elif rt < 0.25 * d:
            warnings.append(f"Smyčka trochoidy má jen poloměr {rt:.2f} mm (drážka {w:.2f} mm, fréza Ø{d:g}) – "
                            "fréza jde skoro plnou šířkou. Lepší je menší fréza nebo víc vrstev.")
        if p["zaber"] > 0.5 * d:
            warnings.append(f"Boční záběr {p['zaber']:g} mm je přes polovinu průměru – u trochoidy se bere malý.")
    elif p["krok_vnoreni"] > p["freza"]:
        warnings.append(f"Krok vnoření {p['krok_vnoreni']:g} mm je větší než průměr frézy – na dřevo hodně.")
    if geometry(p)[1] > 3 * p["freza"] * 2.5:
        warnings.append("Hloubka zubu je vůči frézě velká – ověřte délku břitu.")
    return errors, warnings


class _Path:
    """Záznam pohybů jako v originále: chybějící osy se doplní z aktuální polohy."""

    def __init__(self, feed: float, rapid_feed: float):
        self.moves: list[Move] = []
        self.pos = (0.0, 0.0, SAFE_Z)
        self.feed = feed
        self.rapid_feed = rapid_feed

    def move(self, x=None, y=None, z=None, rapid=False):
        x = self.pos[0] if x is None else x
        y = self.pos[1] if y is None else y
        z = self.pos[2] if z is None else z
        if math.dist((x, y, z), self.pos) < 1e-9:
            return
        self.moves.append(Move("rapid" if rapid else "feed", x, y, z, self.rapid_feed if rapid else self.feed))
        self.pos = (x, y, z)


def _program(p: dict, ofs: float, cfg: MachineConfig, tool: Tool) -> tuple[Toolpath, list[tuple[float, float]]]:
    d = p["freza"]
    r = d / 2
    t = p["tloustka_prkna"]
    sz = p["sirka_prkna"] / p["pocet_zubu"]
    feed = min(p["posuv"], cfg.machine.max_feed)
    rapid = min(cfg.machine.rapid_feed, cfg.machine.max_feed)
    path = _Path(feed, rapid)
    ops: list[Operation] = []
    slots = []

    def vrstva(x, z, leve):
        path.move(z=z)
        xL = x + d + leve
        xR = x + sz - p["drveni"]
        y_bot, y_top = r, t + r
        # obrys: levá stěna, horní líc, pravá stěna (obě stěny sousledně při M3)
        path.move(y=y_top)
        path.move(x=xR)
        path.move(y=y_bot)
        # zbytek mezi stěnami průjezdy skrz celou tloušťku, rozestup nejvýš d − 0,1
        mezery = max(1, math.ceil((xR - xL) / (d - 0.1) - EPS))
        krok = (xR - xL) / mezery
        y = y_bot
        for i in range(1, mezery):
            y = y_top if y == y_bot else y_bot
            path.move(x=xR - i * krok)
            path.move(y=y)
        path.move(x=xL, y=0)

    n = 0
    first = True
    while True:
        x = n * sz + ofs
        leve = 0.0 if first else p["drveni"]
        path.moves = []
        path.move(x + d + leve, 0, SAFE_Z, rapid=True)
        z = -p["krok_vnoreni"]
        while z > -p["hloubka_zubu"] + EPS:
            vrstva(x, z, leve)
            z -= p["krok_vnoreni"]
        vrstva(x, -p["hloubka_zubu"], leve)  # poslední vrstva vždy na plnou hloubku
        path.move(z=SAFE_Z, rapid=True)
        # drážka v souřadnicích stroje: od levé stěny po pravou (fréza ± r)
        slots.append((x + d + leve - r, x + sz - p["drveni"] + r))
        ops.append(Operation(f"drážka {len(ops) + 1}: X {x + d + leve - r:.3f}…{x + sz - p['drveni'] + r:.3f}",
                             path.moves))
        first = False
        n += 2
        if n * sz + ofs >= p["sirka_prkna"]:
            break
    path.moves = []
    path.move(0, 0, SAFE_Z, rapid=True)
    if path.moves:
        ops.append(Operation("návrat nad nulu", path.moves))
    return Toolpath(ops, tool, (0.0, 0.0, SAFE_Z)), slots


def _slots(p: dict, ofs: float) -> list[tuple[float, float, bool, bool]]:
    """Drážky v souřadnicích prkna (X od levé hrany): (od, do, levá stěna, pravá stěna).

    Stěna na kraji prkna neexistuje – drážka tam přejede přes hranu o 1 mm a nedokončuje se.
    """
    sz = p["sirka_prkna"] / p["pocet_zubu"]
    W, dr = p["sirka_prkna"], p["drveni"]
    out = []
    n = 0
    while n * sz + ofs < W - EPS:
        x = n * sz + ofs
        left, right = x > EPS, x + sz < W - EPS
        out.append((x + dr if left else -1.0, x + sz - dr if right else W + 1.0, left, right))
        n += 2
    return out


def _wall_order(walls, y_now, y_front):
    """Stěnu, která začíná na straně, kde fréza právě je, vzít první (pravá jede zepředu, levá zezadu)."""
    at_front = abs(y_now - y_front) < 1e-6
    return sorted(walls, key=lambda w: 0 if (w[2] > 0) == at_front else 1)


def _program_nova(p: dict, ofs: float, cfg: MachineConfig, tool: Tool, metoda: str = "pasy"
                  ) -> tuple[Toolpath, list[tuple[float, float]]]:
    """Hrubování (pásy středem nebo trochoida celým břitem) + dokončení stěn (viz popis modulu)."""
    m = cfg.machine
    d = tool.diameter
    r = d / 2
    t, H = geometry(p)
    f_rough = min(p["posuv_hrub"], m.max_feed)
    f_fin = min(p["posuv_dok"], m.max_feed)
    f_plunge = min(p["posuv_zanor"], m.max_feed)
    rapid = min(m.rapid_feed, m.max_feed)
    # souřadnice stroje: nula dotykem frézy na levém předním rohu → prkno začíná o r dál v X i Y
    y_front, y_back = r - p["prejezd"], r + t + p["prejezd"]
    y_mid = r + t / 2
    path = _Path(f_rough, rapid)
    ops: list[Operation] = []
    cut_slots = []

    def go(x=None, y=None, z=None, f=None, rapid_move=False):
        path.feed = f or f_rough
        path.move(x, y, z, rapid=rapid_move)

    def circle(xc, yc, rt):
        """Celá smyčka G3 (proti směru hodin = sousledně uvnitř drážky) z východního bodu."""
        z = path.pos[2]
        path.moves.append(Move("arc", xc - rt, yc, z, f_rough, xc, yc, False))
        path.moves.append(Move("arc", xc + rt, yc, z, f_rough, xc, yc, False))
        path.pos = (xc + rt, yc, z)

    def levels_by_step(step):
        out, z = [], -step
        while z > -H + EPS:
            out.append(z)
            z -= step
        return out + [-H]

    for i, (a, b, has_l, has_r) in enumerate(_slots(p, ofs)):
        s_l = p["pridavek"] if has_l else 0.0
        s_r = p["pridavek"] if has_r else 0.0
        avail = (b - a) - d
        if s_l + s_r > avail:  # drážka skoro jako fréza: přídavek zmenšit
            k = max(avail, 0.0) / (s_l + s_r)
            s_l, s_r = s_l * k, s_r * k
        xmin, xmax = a + r + s_l + r, b - r - s_r + r  # střed frézy, souřadnice stroje (+ r)
        if xmax < xmin:
            xmin = xmax = (a + b) / 2 + r
        label = f"drážka {i + 1}: X {a + r:.3f}…{b + r:.3f}"
        path.moves = []

        if metoda == "trochoida":
            # ---- hrubování smyčkami celým břitem, z obou ploch ke středu (nebo skrz)
            xc, rt = (xmin + xmax) / 2, (xmax - xmin) / 2
            ae = p["zaber"]
            two = p["dve_strany"]
            go(xc + rt, y_front, SAFE_Z, rapid_move=True)
            halves = [(+1, y_front, (y_mid + PRESAH) if two else (r + t))]
            if two:
                halves.append((-1, y_back, y_mid - PRESAH))
            # konec, až střed smyčky přejde přes střed tloušťky (smyčky obou polovin se překryjí,
            # u stěn nezůstane nic navíc) nebo u průjezdu skrz přes zadní plochu
            for sgn, y_out, y_stop in halves:
                if abs(path.pos[1] - y_out) > EPS:  # na druhou stranu přes bezpečnou výšku
                    go(z=SAFE_Z, rapid_move=True)
                    go(xc + rt, y_out, rapid_move=True)
                for z in [-H * k / p["vrstvy"] for k in range(1, p["vrstvy"] + 1)]:
                    go(z=z, f=f_plunge)  # mimo materiál
                    face = r if sgn > 0 else r + t  # plocha, ze které se vjíždí
                    yk = face - sgn * (rt + r)  # smyčka se plochy právě dotkne
                    go(x=xc + rt)
                    while True:
                        go(y=yk)
                        if rt > 0.01:
                            circle(xc, yk, rt)
                        if sgn * yk >= sgn * y_stop - EPS:
                            break
                        yk += sgn * ae
                    go(y=y_out, f=rapid)  # zpět vyfrézovanou stopou ven
            ops.append(Operation(f"{label} – hrubování trochoidou", path.moves))
            path.moves = []
        else:
            span = xmax - xmin
            n = max(1, math.ceil(span / (p["rozestup"] / 100 * d) - EPS)) if span > 1e-6 else 0
            strips = [xmin + span * j / n for j in range(n + 1)] if n else [xmin]
            c = (xmin + xmax) / 2
            strips.sort(key=lambda x: (abs(x - c), x))  # od středu ke krajům
            # ---- hrubování pásy
            go(strips[0], y_front, SAFE_Z, rapid_move=True)
            if p["dve_strany"]:
                # každý pás jen vjíždí z plochy ke středu a vrací se svou stopou – nikde nevyjede z plochy;
                # nejdřív všechny vrstvy zepředu, pak všechny zezadu (jen jeden přejezd)
                for y_out, y_stop in ((y_front, y_mid + PRESAH), (y_back, y_mid - PRESAH)):
                    if abs(path.pos[1] - y_out) > EPS:
                        go(z=SAFE_Z, rapid_move=True)
                        go(strips[0], y_out, rapid_move=True)
                    for z in levels_by_step(p["krok_vnoreni"]):
                        go(z=z, f=f_plunge)
                        for x in strips:
                            go(x=x)
                            go(y=y_stop)
                            go(y=y_out, f=rapid)
            else:  # skrz celou tloušťku, střídavě tam a zpět
                for z in levels_by_step(p["krok_vnoreni"]):
                    go(z=z, f=f_plunge)  # vždy mimo materiál (před nebo za prknem)
                    for x in strips:
                        go(x=x)
                        go(y=y_back if abs(path.pos[1] - y_front) < EPS else y_front)
            ops.append(Operation(f"{label} – hrubování", path.moves))
            path.moves = []

        # ---- dokončení stěn; sgn = směr v Y, kterým stěna jede sousledně
        if abs(path.pos[1] - y_front) > EPS and abs(path.pos[1] - y_back) > EPS:
            go(z=SAFE_Z, rapid_move=True)
            go(y=y_front, rapid_move=True)
        walls = []
        climb = 1 if p["sousledne"] else -1
        if has_l:
            walls.append((a + r + r, xmin, -climb))  # levá stěna: sousledně −Y
        if has_r:
            walls.append((b - r + r, xmax, +climb))  # pravá stěna: sousledně +Y
        nf = p["kroky_dok"]
        passes = 2 if p["naprazdno"] else 1
        for j in range(1, nf + 1):
            z = -H * j / nf
            for xw, xoff, sgn in [w for _ in range(passes) for w in _wall_order(walls, path.pos[1], y_front)]:
                if p["dok_dve_strany"]:
                    # z přední plochy ke středu, odskok na hrubovaný pás, přejezd dozadu, ze zadní ke středu
                    for y0, y1, yend in ((y_front, y_mid + PRESAH, y_back), (y_back, y_mid - PRESAH, y_front)):
                        if abs(path.pos[1] - y0) > EPS:
                            go(x=xoff, f=f_fin)
                            go(y=y0, f=f_fin)
                        go(z=z, f=f_plunge)
                        go(x=xw, f=f_fin)
                        go(y=y1, f=f_fin)
                        go(x=xoff, f=f_fin)
                        go(y=yend, f=f_fin)
                else:  # celá stěna jedním směrem (sousledně): výjezd tam, kde břit tlačí hranu dovnitř
                    y0, y1 = (y_front, y_back) if sgn > 0 else (y_back, y_front)
                    if abs(path.pos[1] - y0) > EPS:
                        go(x=xoff, f=f_fin)
                        go(y=y0, f=f_fin)
                    go(z=z, f=f_plunge)
                    go(x=xw, f=f_fin)
                    go(y=y1, f=f_fin)
        go(z=SAFE_Z, rapid_move=True)
        if path.moves:
            ops.append(Operation(f"{label} – dokončení stěn", path.moves))
        cut_slots.append((a + r, b + r))
    path.moves = []
    go(0, 0, SAFE_Z, rapid_move=True)
    if path.moves:
        ops.append(Operation("návrat nad nulu", path.moves))
    return Toolpath(ops, tool, (0.0, 0.0, SAFE_Z)), cut_slots


def generate(params: dict, cfg: MachineConfig, metoda: str | None = None) -> ZubokResult:
    """metoda: "zubok" (původní), "pasy" (hrubování pásy), "trochoida"; None = podle nova_draha."""
    p = coerce(params)
    metoda = _metoda(p, metoda)
    if metoda != "zubok":
        p["nova_draha"] = True
    errors, _ = check(p, cfg, metoda)
    if errors:
        raise ValueError("; ".join(errors))
    d = cut_diameter(p)
    ty, H = geometry(p)
    tool = Tool("Z", "Válcová", "flat", d, max(H + 1, 15.0))
    sz = p["sirka_prkna"] / p["pocet_zubu"]
    if metoda == "zubok":
        a, sa = _program(p, 0.0, cfg, tool)
        b, sb = _program(p, sz, cfg, tool)
    else:
        a, sa = _program_nova(p, 0.0, cfg, tool, metoda)
        b, sb = _program_nova(p, sz, cfg, tool, metoda)
    r = d / 2
    board = (r, r + p["sirka_prkna"], r, r + ty, -H, 0.0)
    return ZubokResult(a, b, sz, board, sa, sb)


DEFAULT_ZERO = WorkZero("LF", "top", True)  # jako v zubok-online: dotyk frézy na rohu prkna


def zero_offset(res: ZubokResult, zero: WorkZero) -> tuple[float, float, float]:
    """Poloha zvolené nuly v souřadnicích generátoru (ty mají nulu dotykem frézy na levém předním rohu)."""
    return zero_point(res.board, zero, res.a.tool.radius)


def gcode(params: dict, cfg: MachineConfig, nazev: str = "zubok",
          zero: WorkZero = DEFAULT_ZERO, metoda: str | None = None) -> tuple[str, str, ZubokResult]:
    """G-code pro prkno A a B."""
    from ..cam.gcode import to_gcode

    res = generate(params, cfg, metoda)
    p = coerce(params)
    metoda = _metoda(p, metoda)
    if metoda != "zubok":
        p["nova_draha"] = True
    off = zero_offset(res, zero)
    stack = f" × {p['prken']} prkénka k sobě" if p["nova_draha"] and p["prken"] > 1 else ""
    notes = [
        "zubok – prstový spoj",
        f"šířka zubu {res.sirka_zubku:.3f} mm, {p['pocet_zubu']} zubů, hloubka {geometry(p)[1]:g} mm",
        f"tloušťka prkna {p['tloustka_prkna']:g} mm{stack}, drvení {p['drveni']:g} mm"
        + {"zubok": f", krok {p['krok_vnoreni']:g} mm", "pasy": f", krok hrubování {p['krok_vnoreni']:g} mm",
           "trochoida": f", trochoida: záběr {p['zaber']:g} mm, {p['vrstvy']} vrstv."}[metoda],
        *([f"{'' if p['sousledne'] else 'ne'}sousledné dokončení: šířka řezu {cut_diameter(p):g} mm, přídavek {p['pridavek']:g} mm, "
           f"dokončení {p['kroky_dok']}× do hloubky{', naprázdno' if p['naprazdno'] else ''}"
           f"{', ze dvou stran' if p['dve_strany'] else ''}"] if p["nova_draha"] else []),
        "prkno stojí čelem nahoru, X podél šířky prkna, Y přes tloušťku",
    ]
    note = describe(zero, cut_diameter(p)).replace("horní plocha", "čelo prkna")
    ta = to_gcode(shift_toolpath(res.a, off), cfg, f"{nazev} – prkno A", notes=notes + ["prkno A"], zero_note=note)
    tb = to_gcode(shift_toolpath(res.b, off), cfg, f"{nazev} – prkno B",
                  notes=notes + ["prkno B (posunuté o jeden zub)"], zero_note=note)
    return ta, tb, res


def load_yml(path) -> dict:
    """Načte parametry ze .yml souboru zubok-online nebo rezbar (název, parametry, případně nula "_zero")."""
    import yaml

    from pathlib import Path

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("Soubor neobsahuje parametry.")
    out = {k: data[k] for k in ALL_DEFAULTS if k in data}
    if data.get("metoda") in METODY:
        out["_metoda"] = data["metoda"]
    if "nazev" in data:
        out["nazev"] = str(data["nazev"])
    nula = data.get("nula")
    if isinstance(nula, dict):
        out["_zero"] = WorkZero(str(nula.get("xy", "LF")), str(nula.get("z", "top")), bool(nula.get("dotyk", False)))
    return out


def save_yml(path, params: dict, nazev: str, zero: WorkZero | None = None, metoda: str | None = None) -> None:
    """Uloží parametry do .yml (stejné klíče jako zubok-online), aby šel G-code snadno zopakovat."""
    specs = PARAMS_T if metoda == "trochoida" else PARAMS
    keys = [sp.name for sp in specs]
    import yaml

    from pathlib import Path

    p = coerce(params)
    data = {"nazev": nazev, **{k: p[k] for k in keys}}
    if metoda:
        data["metoda"] = metoda
    if zero is not None:
        data["nula"] = {"xy": zero.xy, "z": zero.z, "dotyk": zero.touch}
    text = "# rezbar – prstový spoj; v rezbaru načti tlačítkem „Načíst .yml…“\n"
    text += yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    Path(path).write_text(text, encoding="utf-8")
