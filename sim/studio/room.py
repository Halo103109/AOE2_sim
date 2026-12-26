"""One live local referee, detachable renderer, explicit participant commands."""
from __future__ import annotations

import time

from .archive import Tape
from .battle import Battle
from .branch import Points, bindings, pick, restore
from .clock import Pacer
from .scenes import build, fields
from ..session.codec import require

SLICE = .03     # seconds of simulation before the server looks at the page again
# Pictures per second at most, and the part of the simulation's time that they may take. Only the
# display changes: every tick, decision, recorded frame and restore point stays.
DISPLAYS = {"smooth": (25, .25), "fast": (4, .05)}
BEHIND = 25     # pictures that a slow page may be behind while every tick has one: a second or more


class Room:
    def __init__(self, profiles, store, scripts=None, maps=None):
        self.profiles = profiles
        self.maps = maps
        self.store = store
        self.scripts = scripts or {}
        self.battle = self.tape = self.points = self.seat = None
        self._shown_ground = None
        self.clock = Pacer()
        self.display = "smooth"
        self.waiting = False    # set by the server when a command arrives during a pulse
        self.changed()
        self.last_frame = self.cost = 0.
        self.stale = False
        self.attached = False

    def reset_timer(self):
        self.clock.reset(time.monotonic())
        self.last_frame = 0.

    def message(self, *, meta=False, ack=None, whole=False):
        if not self.battle:
            return dict(type="ready", ack=ack)
        b = self.battle
        result = dict(type="state", status=b.status(), actual=self.clock.actual,
                      seat=self.seat, frame=self.picture(), ack=ack,
                      saved=self.saved, saveError=self.save_error,
                      points=self.points.ticks, pointsError=self.points.reason,
                      # What happened on every tick since the last message, also on ticks without a picture.
                      actions=self.tape.film.news(self.seat, whole=meta or whole))
        result["display"] = self.display
        self.stale = False
        # A reconnect, branch or perspective change must not put the
        # referee's hidden terrain back in the selected seat's payload.
        # Re-send the layer only after a visible tile actually changes.
        fixed = "mapKey" in b.s.source
        ground = None
        if fixed and self.seat is not None:
            from ..maps import fog
            grid = fog.terrain(b.s.controllers[self.seat])
            ground = (self.seat, grid.rows, grid.heights)
        if meta or fixed and (whole or ground != self._shown_ground):
            info = b.info()
            if ground is not None:
                info.update(rows=list(ground[1]), heights=ground[2])
            result.update(meta=info)
        self._shown_ground = ground
        return result

    def picture(self):
        return self.tape.picture(self.battle) if self.seat is None else self.battle.snapshot(self.seat)

    @property
    def dense(self):
        """At an ordinary speed every tick has a picture, and the page's timeline has every tick."""
        return 0 < self.battle.speed * self.battle.world.hz <= DISPLAYS["smooth"][0]

    @property
    def window(self):
        """Pictures that may be on the way to the page."""
        return BEHIND if self.dense else 1

    def interval(self):
        """Seconds between two pictures. A picture that is expensive to make is made less often."""
        rate, share = DISPLAYS["smooth" if self.battle.speed else self.display]
        if self.dense:
            return 0
        return min(1., max(1 / rate, self.cost / share))

    def adopt(self, battle, tape, points, seat=None):
        """Replace the current run in one place, after everything new is complete."""
        self.battle, self.tape, self.points, self.seat = battle, tape, points, seat
        self.changed()
        self.reset_timer()

    def changed(self):
        self.file = self.saved = self.save_error = None
        self.points_saved = False

    def sample(self, battle):
        self.tape.capture(battle)
        self.points.capture(battle)

    def save(self):
        if self.store is None:
            return
        if self.saved is None:
            self.points.capture(self.battle, True)
            self.file = self.store.save(self.tape, self.battle)
            self.saved = self.file.name
            self.save_error = None
        if not self.points_saved:
            try:
                self.store.save_points(self.file, self.battle, self.points)
                self.points_saved, self.save_error = True, None
            except (OSError, ValueError) as exc:
                # The replay is complete on its own. Only branching from it later is lost.
                self.save_error = f"回放已保存，但精确恢复点未能保存：{exc}"

    def preserve(self):
        """Keep the current run on disk, still able to continue, before another replaces it."""
        self.battle.pause()
        self.save()
        if self.saved is None or not self.points_saved:
            raise ValueError(f"未能完整保存原对局，已取消分支。{self.save_error or '没有可用的保存位置'}")
        return self.saved

    def _build(self, config, mode):
        options = {"maps": self.maps} if "mapKey" in config else {}
        return Battle(build(config, self.profiles[mode], scripts=self.scripts, **options))

    def branch(self, req):
        """Start a new run from an exact point. The source run and its files stay as they are."""
        name, tick = req.get("replay"), req.get("tick")
        if name is None:
            b = self.battle
            if b is None:
                raise ValueError("请先创建对局")
            b.pause()
            if tick == b.world.tick:
                self.points.capture(b, True)
            point, run, config, bound = self.points.at(tick), b.run["id"], b.s.source, bindings(b)
            mode, seat, speed = b.s.mode, self.seat, b.speed
        else:
            if self.battle is not None:
                raise ValueError("请先返回配置，再从回放分支")
            if self.store is None:
                raise ValueError("找不到该回放")
            with self.store.points(name) as (stream, body):
                point = pick(stream, body, tick)
            run, config, bound, mode = body["run"], body["config"], body["bindings"], body["mode"]
            seat, speed = None, req.get("speed", 1)
        new = self._build(config, mode)
        require(bindings(new) == bound, "当前规则、脚本或开局与原对局不同，不能精确恢复")
        restore(point, new)
        new.set_speed(speed)
        if name is None:
            name = self.preserve()
        new.run["parent"] = dict(run=run, replay=name, tick=point.tick, state=point.state,
                                 checksum=new.world.checksum())
        points = Points(new)
        require(points.rows and points.rows[0].state == point.state, "分支起点与原状态不一致")
        self.adopt(new, Tape(new), points, seat)

    def finish(self):
        if self.battle.closed and not self.saved and not self.save_error:
            try:
                self.save()
            except (OSError, ValueError) as exc:
                self.save_error = str(exc)

    def command(self, req):
        fields(req, "id op config speed seat change tick replay display")
        op, request_id = req.get("op"), req.get("id")
        if type(request_id) is not int or not 0 <= request_id < 2**52:
            raise ValueError("请求编号错误")
        if op == "load":
            cfg = req["config"]
            if not isinstance(cfg, dict) or cfg.get("mode") not in ("arena", "match"):
                raise ValueError("请选择有效的演练模式")
            new = self._build(cfg, cfg["mode"])
            new.set_speed(req.get("speed", 1))
            self.adopt(new, Tape(new), Points(new))
            return self.message(meta=True, ack=request_id)
        if op == "clear":
            self.adopt(None, None, None)
            return self.message(ack=request_id)
        if op == "branch":
            self.branch(req)
            return self.message(meta=True, ack=request_id)
        if op == "display":
            if req.get("display") not in tuple(DISPLAYS):
                raise ValueError("无效的显示方式")
            self.display = req["display"]
            return self.message(ack=request_id)
        if self.battle is None:
            raise ValueError("请先创建对局")
        b = self.battle
        if op == "play":
            b.start()
        elif op == "pause":
            b.pause()
            self.points.capture(b, True)
        elif op == "speed":
            b.set_speed(req["speed"])
        elif op in ("tick", "decision"):
            b.single(op == "decision", sampled=self.sample)
            self.changed()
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
            self.points.capture(b, True)
            self.changed()
        elif op == "save":
            b.pause()
            self.save()
        elif op != "sync":
            raise ValueError("未知操作")
        if op in ("play", "pause", "speed"):
            self.reset_timer()
        self.finish()
        return self.message(meta=op == "sync", ack=request_id, whole=op == "view")

    def pulse(self, *, wanted=True):
        """Run the ticks that are due, one at a time, and return a message if a picture is due.

        ``wanted`` is false while the page still works on the last picture. Then none is made, so
        nothing can queue up and nothing that a message carries is thrown away.
        """
        b = self.battle
        if not b or not b.running:
            return None
        tick, hz, start = b.world.tick, b.world.hz, time.monotonic()
        due = self.clock.due(start, hz, b.speed)
        if due:
            self.changed()
            self.stale = True
            while True:
                b.advance(1, sampled=self.sample)
                now, ran = time.monotonic(), b.world.tick - tick
                if b.closed or self.waiting or self.dense or now - start >= SLICE or b.speed and ran >= due:
                    break
            if b.speed:
                self.clock.defer(max(0, due - ran))
            self.clock.measure(now, ran, hz)
            self.finish()
        now = time.monotonic()
        if b.closed or wanted and self.stale and now - self.last_frame >= self.interval():
            result = self.message()
            self.last_frame = time.monotonic()
            self.cost = self.last_frame - now
            return result
        return None
