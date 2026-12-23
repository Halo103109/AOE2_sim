"""One live local referee, detachable renderer, explicit participant commands."""
from __future__ import annotations

import time

from .archive import Tape
from .battle import Battle
from .clock import Pacer
from .scenes import build, fields


class Room:
    def __init__(self, profiles, store, scripts=None):
        self.profiles = profiles
        self.store = store
        self.scripts = scripts or {}
        self.battle = self.tape = self.seat = None
        self.clock = Pacer()
        self.saved = self.save_error = None
        self.last_frame = 0.
        self.attached = False

    def reset_timer(self):
        self.clock.reset(time.monotonic())
        self.last_frame = 0.

    def message(self, *, meta=False, ack=None):
        if not self.battle:
            return dict(type="ready", ack=ack)
        b = self.battle
        result = dict(type="state", status=b.status(), actual=self.clock.actual,
                      seat=self.seat, frame=b.snapshot(self.seat), ack=ack,
                      saved=self.saved, saveError=self.save_error)
        if meta:
            result.update(meta=b.info())
        return result

    def save(self):
        if self.saved is None and self.store is not None:
            self.saved = self.store.save(self.tape, self.battle)
            self.save_error = None

    def finish(self):
        if self.battle.closed and not self.saved and not self.save_error:
            try:
                self.save()
            except (OSError, ValueError) as exc:
                self.save_error = str(exc)

    def command(self, req):
        fields(req, "id op config speed seat change")
        op, request_id = req.get("op"), req.get("id")
        if type(request_id) is not int or not 0 <= request_id < 2**52:
            raise ValueError("请求编号错误")
        if op == "load":
            cfg = req["config"]
            if not isinstance(cfg, dict) or cfg.get("mode") not in ("arena", "match"):
                raise ValueError("请选择有效的演练模式")
            new = Battle(build(cfg, self.profiles[cfg["mode"]], scripts=self.scripts))
            new.set_speed(req.get("speed", 1))
            tape = Tape(new)
            self.battle, self.tape = new, tape
            self.seat = self.saved = self.save_error = None
            self.reset_timer()
            return self.message(meta=True, ack=request_id)
        if op == "clear":
            self.battle = self.tape = self.seat = self.saved = self.save_error = None
            self.reset_timer()
            return self.message(ack=request_id)
        if self.battle is None:
            raise ValueError("请先创建对局")
        b = self.battle
        if op == "play":
            b.start()
        elif op == "pause":
            b.pause()
        elif op == "speed":
            b.set_speed(req["speed"])
        elif op in ("tick", "decision"):
            b.single(op == "decision", sampled=self.tape.capture)
            self.saved = self.save_error = None
        elif op == "view":
            seat = req["seat"]
            if seat is not None and (type(seat) is not int or seat not in b.world.players):
                raise ValueError("无效席位")
            self.seat = seat
        elif op == "edit":
            if self.seat is not None:
                raise ValueError("请在全图视角下操作")
            b.amend(req["change"])
            self.tape.capture(b, True)
            self.saved = self.save_error = None
        elif op == "save":
            b.pause()
            self.save()
        elif op != "sync":
            raise ValueError("未知操作")
        if op in ("play", "pause", "speed"):
            self.reset_timer()
        self.finish()
        return self.message(meta=op == "sync", ack=request_id)

    def pulse(self):
        b = self.battle
        if not b or not b.running:
            return None
        tick, hz = b.world.tick, b.world.hz
        n = self.clock.due(time.monotonic(), hz, b.speed)
        if not n:
            return None
        self.saved = self.save_error = None
        b.advance(n, sampled=self.tape.capture)
        now = time.monotonic()
        self.clock.measure(now, b.world.tick - tick, hz)
        self.finish()
        if b.closed or now - self.last_frame >= 1 / 25:
            self.last_frame = now
            return self.message()
        return None
