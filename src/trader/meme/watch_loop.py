"""The wallet watch's network loop (ADR-085): public Solana RPC websocket + DexScreener. READ-ONLY.

All decisions live in ``walletwatch.WatchState``; this file only moves bytes. It subscribes to
``logsSubscribe`` (``mentions`` one wallet each), reads every new signature once with
``getTransaction`` at a gentle pace, polls DexScreener for recently bought coins, writes
events through ``EventLog`` and saves a heartbeat to ``data/state/meme-watch.json``.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp

from trader.meme.recorder import EventLog
from trader.meme.sources import DEX_BATCH, TRUSTED_QUOTES, Sources
from trader.meme.walletwatch import WatchSettings, WatchState, looks_like_trade


def _now() -> str:
    return datetime.now(UTC).isoformat()


class WatchLoop:
    """Runs until ``stop`` is set; reconnects with backoff when the feed drops."""

    def __init__(
        self,
        settings: WatchSettings,
        follow_file: Path,
        state_file: Path,
        log: EventLog,
        sources: Sources,
        say: Callable[[str], None],
    ) -> None:
        """
        Create the loop.

        Args:
            settings (WatchSettings): Watch settings.
            follow_file (Path): ``data/state/meme-follow-wallets.json``.
            state_file (Path): Heartbeat file.
            log (EventLog): Writer for ``data/meme/watch``.
            sources (Sources): DexScreener reader (rate limited).
            say (Callable[[str], None]): Status line printer.
        """
        self.s = settings
        self.state = WatchState(settings)
        self.follow_file = follow_file
        self.state_file = state_file
        self.log = log
        self.sources = sources
        self.say = say
        self.stop = asyncio.Event()
        self.queue: asyncio.Queue[tuple[str, str, float]] = asyncio.Queue(maxsize=5000)
        self.subs: dict[int, str] = {}
        self.to_mute: list[str] = []
        self.to_snap: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self.open_file = state_file.with_name("follow-summary.json")  # the follow lane's
        self.muted_file = state_file.with_name("meme-watch-muted.json")
        self.last_msg: str | None = None

    def _write(self, events: list[dict[str, Any]]) -> None:
        if events:
            self.log.write(datetime.now(UTC), events)

    def _heartbeat(self) -> None:
        data = {
            "updated_utc": _now(),
            "last_msg_utc": self.last_msg,
            "wallets": len(self.state.followed),
            "subscribed": len(self.subs),
            "queued": self.queue.qsize(),
            "muted": len(self.state.muted),
            "counts": self.state.counts,
        }
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def _load_muted(self) -> None:
        try:
            data = json.loads(self.muted_file.read_text(encoding="utf-8"))
            self.state.muted = {str(w) for w in data.get("wallets") or []}
        except (OSError, ValueError, AttributeError):
            self.state.muted = set()

    def _save_muted(self) -> None:
        tmp = self.muted_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"wallets": sorted(self.state.muted)}), encoding="utf-8")
        os.replace(tmp, self.muted_file)

    async def run(self) -> None:
        """Connect, subscribe, read, and keep going until stopped."""
        self._load_muted()
        self.state.load_followed(self.follow_file)
        async with aiohttp.ClientSession() as http:
            workers = [
                asyncio.create_task(self._reader(http)),
                asyncio.create_task(self._prices()),
                asyncio.create_task(self._holders()),
                asyncio.create_task(self._beats()),
            ]
            backoff = 1.0
            while not self.stop.is_set():
                try:
                    await self._listen(http)
                    backoff = 1.0
                except (TimeoutError, aiohttp.ClientError, OSError) as exc:
                    self.say(f"feed dropped ({type(exc).__name__}); retrying in {backoff:.0f}s")
                self.subs.clear()
                if not self.stop.is_set():
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, self.s.reconnect_max_s)
            for w in workers:
                w.cancel()

    async def _listen(self, http: aiohttp.ClientSession) -> None:
        async with http.ws_connect(self.s.rpc_ws, heartbeat=30) as ws:
            pending: dict[int, str] = {}
            next_id = 1

            async def subscribe(wallets: list[str]) -> None:
                nonlocal next_id
                for w in wallets:
                    pending[next_id] = w
                    await ws.send_json(
                        {
                            "jsonrpc": "2.0",
                            "id": next_id,
                            "method": "logsSubscribe",
                            "params": [{"mentions": [w]}, {"commitment": "confirmed"}],
                        }
                    )
                    next_id += 1

            await subscribe(self.state.followed)
            self.say(f"listening for {len(self.state.followed)} wallets")
            last_list = asyncio.get_running_loop().time()
            while not self.stop.is_set():
                try:
                    msg = await ws.receive(timeout=5)
                except TimeoutError:
                    msg = None
                if msg is not None:
                    if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        raise aiohttp.ClientError("websocket closed")
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        self._on_ws(json.loads(msg.data), pending)
                while self.to_mute:
                    w = self.to_mute.pop()
                    for sub_id, sw in list(self.subs.items()):
                        if sw == w:
                            del self.subs[sub_id]
                            await ws.send_json(
                                {
                                    "jsonrpc": "2.0",
                                    "id": 0,
                                    "method": "logsUnsubscribe",
                                    "params": [sub_id],
                                }
                            )
                    self.say(f"muted {w[:8]}: more than {self.s.max_swaps_per_hour} trades an hour")
                now = asyncio.get_running_loop().time()
                if now - last_list >= self.s.follow_list_every_s:
                    last_list = now
                    old = set(self.subs.values()) | set(pending.values())
                    if self.state.load_followed(self.follow_file):
                        new = [w for w in self.state.followed if w not in old]
                        gone = {w for w in old if w not in self.state.followed}
                        for sub_id, w in list(self.subs.items()):
                            if w in gone:
                                del self.subs[sub_id]
                                await ws.send_json(
                                    {
                                        "jsonrpc": "2.0",
                                        "id": 0,
                                        "method": "logsUnsubscribe",
                                        "params": [sub_id],
                                    }
                                )
                        await subscribe(new)

    def _on_ws(self, msg: dict[str, Any], pending: dict[int, str]) -> None:
        if "id" in msg and msg.get("id") in pending and isinstance(msg.get("result"), int):
            self.subs[msg["result"]] = pending.pop(msg["id"])
            return
        if msg.get("method") != "logsNotification":
            return
        params = msg.get("params") or {}
        wallet = self.subs.get(int(params.get("subscription") or -1))
        value = (params.get("result") or {}).get("value") or {}
        sig = value.get("signature")
        self.last_msg = _now()
        if not wallet or not sig or value.get("err") is not None:
            return
        if not looks_like_trade(value.get("logs")):
            self.state._count("not_trades")
            return
        clock = asyncio.get_running_loop().time()
        if self.state.note_swap(wallet, clock):
            self.to_mute.append(wallet)
            self._save_muted()
            return
        if self.state.is_new(sig):
            try:
                self.queue.put_nowait((wallet, sig, clock))
            except asyncio.QueueFull:
                self.state._count("dropped")

    async def _reader(self, http: aiohttp.ClientSession) -> None:
        gap = 1.0 / self.s.tx_reads_per_s
        while True:
            wallet, sig, queued_at = await self.queue.get()
            if wallet in self.state.muted:
                continue
            if asyncio.get_running_loop().time() - queued_at > self.s.max_queue_s:
                # Reason: a copy trade seen late is worse than none: the wallet may be out.
                self.state._count("stale")
                continue
            body = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "getTransaction",
                "params": [
                    sig,
                    {
                        "encoding": "jsonParsed",
                        "commitment": "confirmed",
                        "maxSupportedTransactionVersion": 0,
                    },
                ],
            }
            result = None
            for _ in range(3):
                try:
                    async with http.post(
                        self.s.rpc_http, json=body, timeout=aiohttp.ClientTimeout(total=15)
                    ) as resp:
                        result = (await resp.json()).get("result")
                except (TimeoutError, aiohttp.ClientError, ValueError):
                    result = None
                if result is not None:
                    break
                await asyncio.sleep(2)  # Reason: "confirmed" can lag the log by a moment
            self._write(self.state.on_transaction(wallet, sig, result, _now()))
            await asyncio.sleep(gap)

    async def _prices(self) -> None:
        while True:
            self.state.load_open(self.open_file)
            for mint, when in self.state.new_snapshots():
                self.to_snap.put_nowait((mint, when))
                if when == "sale":
                    self._write([{"type": "HOLD_WATCH", "ts": _now(), "mint": mint}])
            coins = self.state.coins_to_price(_now())
            for i in range(0, len(coins), DEX_BATCH):
                try:
                    # Reason: only SOL/USDC/USDT pairs; a pair quoted in a junk token priced a
                    # 0.000039 coin at 0.49 when its real pool emptied (Dec 17).
                    pairs = await asyncio.to_thread(
                        self.sources.pairs, coins[i : i + DEX_BATCH], TRUSTED_QUOTES
                    )
                except (OSError, ValueError):
                    continue
                self._write(self.state.on_prices(pairs, _now()))
            await asyncio.sleep(self.s.price_every_s)

    async def _holders(self) -> None:
        """Read the top holders of coins the lane just bought or sold (ADR-099), one at a time."""
        while True:
            mint, when = await self.to_snap.get()
            try:
                report = await asyncio.to_thread(self.sources.safety, mint)
            except Exception:  # noqa: BLE001 (a cut-off answer must not end this task for good)
                self.state._count("holder_reads_failed")
                continue  # Reason: a late read would not show the moment; the study says unknown
            row = {"type": "HOLDERS", "ts": _now(), "mint": mint, "when": when}
            self._write([{**row, "holders": report["top_holders"]}])
            self.state._count("holder_reads")

    async def _beats(self) -> None:
        while True:
            self._heartbeat()
            await asyncio.sleep(30)
