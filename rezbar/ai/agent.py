"""Chat s Claudem přes Claude Agent SDK; nástroje = příkazy modelu.

Agent běží ve vlastním vlákně s asyncio smyčkou. Každý nástroj se provede
v hlavním vlákně Qt (přes `run_on_main`), aby model i GUI měnilo jediné vlákno.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any, Callable

from .tools import TOOLS, ToolContext, catalog_text, dumps

MODEL = "claude-opus-5-5"
SERVER = "rezbar"

SYSTEM_PROMPT = """Jsi asistent v desktopové aplikaci rezbar pro návrh dílů na 3osou CNC frézu (LinuxCNC),
hlavně ozubených kol a plochých dílů dřevěných automatů. Odpovídáš česky, stručně.

Model měníš výhradně nástroji (add_feature, create_gear_pair, update_params, move_feature, delete_feature,
set_stock, set_cam, undo, redo). Nikdy nepiš G-code ani souřadnice geometrie – ty počítá aplikace.
Jednotky jsou mm a stupně. Souřadnice 0,0 je levý přední roh polotovaru.

Postup: když nevíš, jak projekt vypadá, zavolej get_project. Po změně si přečti `validation` ve výsledku
nástroje; chyby (level=error) uživateli srozumitelně vysvětli a navrhni opravu (např. větší modul,
když se fréza nevejde do mezery mezi zuby). Díly rozmísti tak, aby se nepřekrývaly a byly aspoň
2× průměr frézy od sebe i od okraje polotovaru; v případě potřeby zvětši polotovar (set_stock).
Soukolí: převod 2:1 znamená teeth2 = 2 × teeth1. Pod 17 zubů hrozí podřezání – upozorni na to.
Tloušťku kol drž stejnou jako tloušťku polotovaru (případně ji nastav).

Zpráva uživatele může začínat blokem [Výběr v GUI: …] – „tohle“, „toto kolo“ apod. pak znamená vybraný prvek.

Katalog typů prvků a parametrů:
""" + catalog_text()


class AgentSession:
    """Dlouhodobé sezení s Claudem. Callbacky se volají z vlákna agenta."""

    def __init__(self, ctx: ToolContext, run_on_main: Callable[[Callable[[], Any]], Any],
                 on_text: Callable[[str], None], on_tool: Callable[[str, dict], None],
                 on_done: Callable[[str | None], None], model: str = MODEL):
        self.ctx = ctx
        self.run_on_main = run_on_main
        self.on_text, self.on_tool, self.on_done = on_text, on_tool, on_done
        self.model = model
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name="rezbar-agent")
        self._thread.start()
        self._client = None
        self._busy = False

    # ------------------------------------------------------------- SDK
    def _build_options(self):
        from claude_agent_sdk import ClaudeAgentOptions, create_sdk_mcp_server, tool

        sdk_tools = []
        for spec in TOOLS:
            fn = spec["fn"]

            def make(fn=fn, name=spec["name"]):
                async def handler(args: dict) -> dict:
                    self.on_tool(name, args)
                    result = self.run_on_main(lambda: fn(self.ctx, args))
                    return {"content": [{"type": "text", "text": dumps(result)}]}
                return handler

            sdk_tools.append(tool(spec["name"], spec["description"], spec["schema"])(make()))
        server = create_sdk_mcp_server(SERVER, "1.0.0", sdk_tools)
        names = [f"mcp__{SERVER}__{s['name']}" for s in TOOLS]
        return ClaudeAgentOptions(
            tools=[],  # žádné vestavěné nástroje (soubory, shell) – jen příkazy modelu
            allowed_tools=names,
            mcp_servers={SERVER: server},
            strict_mcp_config=True,  # nenačítat MCP servery z uživatelské konfigurace
            setting_sources=[],  # ani CLAUDE.md a nastavení z disku
            system_prompt=SYSTEM_PROMPT,
            model=self.model,
            effort="medium",
            max_turns=30,
        )

    async def _ensure_client(self):
        if self._client is None:
            from claude_agent_sdk import ClaudeSDKClient

            self._client = ClaudeSDKClient(options=self._build_options())
            await self._client.connect()
        return self._client

    async def _ask(self, prompt: str) -> None:
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

        err = None
        try:
            client = await self._ensure_client()
            await client.query(prompt)
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock) and block.text.strip():
                            self.on_text(block.text)
                elif isinstance(msg, ResultMessage) and msg.is_error:
                    err = msg.result or msg.subtype
        except Exception as e:  # noqa: BLE001 - chybu zobrazíme v chatu
            err = f"{type(e).__name__}: {e}"
            self._client = None
        finally:
            self._busy = False
            self.on_done(err)

    # ------------------------------------------------------------- API pro GUI
    @property
    def busy(self) -> bool:
        return self._busy

    def send(self, text: str, selection_context: str | None = None) -> None:
        if self._busy:
            return
        self._busy = True
        prompt = f"[Výběr v GUI: {selection_context}]\n{text}" if selection_context else text
        asyncio.run_coroutine_threadsafe(self._ask(prompt), self._loop)

    def interrupt(self) -> None:
        if self._client is not None:
            asyncio.run_coroutine_threadsafe(self._client.interrupt(), self._loop)

    def close(self) -> None:
        async def _close():
            if self._client is not None:
                try:
                    await self._client.disconnect()
                except Exception:  # noqa: BLE001
                    pass
        try:
            asyncio.run_coroutine_threadsafe(_close(), self._loop).result(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)


