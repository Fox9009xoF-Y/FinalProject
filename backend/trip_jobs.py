"""單一後端程序內的短期路線搜尋。瀏覽器換傳輸方式時沿用原工作。"""
import asyncio
import json
import logging
from secrets import token_urlsafe
from threading import Event

from fastapi import HTTPException, Query, Response
from fastapi.responses import StreamingResponse, JSONResponse


class SearchJob:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.stop = Event()
        self.changed = asyncio.Event()
        self.frame = dict(version=0, done=False, options=[])

    def publish(self, rows):
        if self.stop.is_set():
            raise InterruptedError
        self.loop.call_soon_threadsafe(self.update, dict(options=rows), False)

    def update(self, result, done):
        if self.stop.is_set() or self.frame["done"]:
            return
        self.frame = dict(result, version=self.frame["version"] + 1, done=done)
        self.changed.set()
        self.changed = asyncio.Event()

    async def read(self, after, timeout):
        if self.frame["version"] <= after and not self.frame["done"]:
            try:
                await asyncio.wait_for(self.changed.wait(), timeout)
            except TimeoutError:
                pass
        return self.frame

    async def run(self, search):
        try:
            result = await asyncio.to_thread(search, self.publish, self.stop.is_set)
        except HTTPException as exc:
            result = dict(detail=exc.detail)
        except InterruptedError:
            if self.stop.is_set():
                return
            result = dict(detail="搜尋中斷")
        except Exception:
            logging.exception("行程搜尋失敗")
            result = dict(detail="行程搜尋失敗，請重新搜尋")
        self.update(result, True)


class TripJobs:
    def __init__(self, app):
        self.jobs = {}
        self.tasks = set()
        self.timers = {}
        path = "/api/trip/jobs/{key}"
        app.get(path)(self.status)
        app.get(path + "/events")(self.stream)
        app.delete(path)(self.remove)

    def expire(self, key, delay):
        if key in self.timers:
            self.timers[key].cancel()
        self.timers[key] = asyncio.get_running_loop().call_later(delay, self.remove, key)

    def start(self, search):
        if len(self.tasks) >= 8 or len(self.jobs) >= 128:
            raise HTTPException(503, "目前搜尋人數較多，請稍後重試")
        key = token_urlsafe(24)
        job = self.jobs[key] = SearchJob()
        self.expire(key, 180)
        task = asyncio.create_task(job.run(search))
        self.tasks.add(task)

        def finish(completed):
            self.tasks.discard(completed)
            if key in self.jobs:
                self.expire(key, 60)
        task.add_done_callback(finish)
        return {"id": key}

    def remove(self, key: str):
        job = self.jobs.pop(key, None)
        if job:
            self.timers.pop(key).cancel()
            job.update(dict(detail="搜尋已取消"), True)
            job.stop.set()
        return Response(status_code=204)

    def close(self):
        for key in list(self.jobs):
            self.remove(key)

    def get(self, key):
        if key not in self.jobs:
            raise HTTPException(404, "搜尋已結束，請重新搜尋")
        return self.jobs[key]

    async def status(self, key: str, after: int = Query(-1, ge=-1)):
        frame = await self.get(key).read(after, 1)
        return JSONResponse(frame, headers={"Cache-Control": "no-store"})

    async def stream(self, key: str):
        job = self.get(key)

        async def events():
            version = -1
            while True:
                frame = await job.read(version, 5)
                version = frame["version"]
                yield "data: " + json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n\n"
                if frame["done"]:
                    break

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})
