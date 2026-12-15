"""讀取北捷公開板南線動態圖的渲染結果。"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from mrt_module import TAIPEI

from .mrt_map import LINES, segment_heading


BL_URL = "https://web.metro.taipei/pages2026/WebCorner/BL"
POLL_SECONDS = 60
MAX_AGE = timedelta(seconds=90)
STATIONS = tuple(f"BL{index:02d}" for index in range(23, 0, -1))
SLOTS = tuple(f"Ypointbox{index}" for index in range(1, 46))
DIRECTIONS = {"上行箭頭": "0", "下行箭頭": "1"}
TERMINALS = {"0": {"南港展覽館", "昆陽"}, "1": {"頂埔", "亞東醫院"}}
SOURCE_TIME = re.compile(r"更新日期時間\s*[：:]\s*(\d{4}/\d{1,2}/\d{1,2})\s*(上午|下午)\s*(\d{1,2}:\d{2}:\d{2})")

RENDERED_BL = r"""() => {
  const visible = element => {
    const rect = element?.getBoundingClientRect();
    return rect?.width > 0 && rect.height > 0 && getComputedStyle(element).visibility === "visible";
  };
  const stationRows = [...document.querySelectorAll('.stationlabel__box a[title^="BL"]')];
  const boxes = [...document.querySelectorAll('.routemap__box[id^="Ypointbox"]')];
  const top = element => element.getBoundingClientRect().top;
  let complete = stationRows.length === 23 && boxes.length === 45;
  const trains = [];
  boxes.forEach((box, index) => {
    const row = stationRows[Math.floor(index / 2)];
    const next = stationRows[Math.floor(index / 2) + 1];
    const items = [...box.querySelectorAll('.train__item')];
    complete &&= items.length === 2 && Boolean(row) && (index % 2 === 0
      ? Math.abs(top(box) - top(row)) <= 2
      : Boolean(next) && top(row) < top(box) && top(box) < top(next));
    for (const item of items.filter(item => item.classList.contains("show")
        || visible(item.querySelector('img[alt="車廂"]')))) {
      const alts = [...item.querySelectorAll('img')].filter(visible).map(image => image.alt);
      complete &&= alts.includes('車廂');
      trains.push({slot: index + 1, arrow: alts.find(alt => ['上行箭頭', '下行箭頭'].includes(alt)),
        destination: alts.find(alt => alt.startsWith('BL-'))});
    }
  });
  return {
    stamp: document.body.innerText.split('\n').find(line => line.includes('更新日期時間'))?.trim(),
    stations: stationRows.map(row => row.title.split(/\s+/)[0]),
    slots: boxes.map(box => box.id), complete, trains,
  };
}"""


@dataclass(frozen=True)
class ObservedTrain:
    stations: tuple[str, ...]
    direction: str
    terminal: str


@dataclass(frozen=True)
class MetroSnapshot:
    updated_at: datetime
    trains: tuple[ObservedTrain, ...]


def decode_bl(data):
    if not (data.get("complete") and tuple(data.get("stations", ())) == STATIONS
            and tuple(data.get("slots", ())) == SLOTS and isinstance(data.get("trains"), list)):
        raise ValueError("板南線畫面的站序或列車位置槽不完整")
    match = SOURCE_TIME.fullmatch(data.get("stamp") or "")
    if not match:
        raise ValueError("板南線畫面缺少有效更新時間")
    date, period, clock = match.groups()
    updated_at = datetime.strptime(f"{date} {clock}", "%Y/%m/%d %I:%M:%S").replace(tzinfo=TAIPEI)
    if period == "下午":
        updated_at += timedelta(hours=12)

    trains = []
    for row in data["trains"]:
        slot = row.get("slot")
        direction = DIRECTIONS.get(row.get("arrow"))
        terminal = (row.get("destination") or "").removeprefix("BL-").removesuffix("站")
        if type(slot) is not int or not 1 <= slot <= len(SLOTS) or terminal not in TERMINALS.get(direction, ()):
            raise ValueError("板南線列車缺少可確認的位置、方向或終點")
        index, between = divmod(slot - 1, 2)
        stations = STATIONS[index:index + 1 + between]
        if direction == "0":
            stations = stations[::-1]
        trains.append(ObservedTrain(stations, direction, terminal))
    return MetroSnapshot(updated_at, tuple(trains))


class RenderedMetroBrowser:
    def __init__(self, url, ready, extract, *, ready_index=0):
        self.url = url
        self.ready = ready
        self.extract = extract
        self.ready_index = ready_index
        self.driver = None
        self.browser = None

    async def __call__(self):
        try:
            from playwright.async_api import Error, async_playwright
        except ImportError as error:
            raise RuntimeError("缺少 WebCorner 的 Playwright 套件") from error
        page = None
        try:
            if self.driver is None:
                self.driver = await async_playwright().start()
            if self.browser is None or not self.browser.is_connected():
                self.browser = await self.driver.chromium.launch(channel="chrome", timeout=12_000)
            page = await self.browser.new_page(viewport={"width": 900, "height": 850})
            response = await page.goto(self.url, wait_until="domcontentloaded", timeout=12_000)
            if response is None or not response.ok:
                raise RuntimeError(f"來源頁回應 HTTP {response.status if response else '未知'}")
            await page.locator(self.ready).nth(self.ready_index).wait_for(state="attached", timeout=8_000)
            return await page.evaluate(self.extract)
        except Error as error:
            raise RuntimeError(f"公開頁暫時無法讀取：{str(error).splitlines()[0]}") from error
        finally:
            if page is not None:
                await page.close()

    async def close(self):
        driver, self.driver = self.driver, None
        self.browser = None
        if driver is not None:
            await driver.stop()


class WebCornerBrowser(RenderedMetroBrowser):
    def __init__(self):
        super().__init__(BL_URL, "#Ypointbox45", RENDERED_BL)


class MetroCache:
    def __init__(self, collector):
        self.collector = collector
        self.latest = None
        self.failed = False

    async def refresh(self, clock):
        try:
            source = decode_bl(await self.collector())
            if source.updated_at > clock() + timedelta(seconds=5):
                raise ValueError("板南線來源時間超前")
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
            self.failed = True
            raise
        if self.latest is None or source.updated_at > self.latest.updated_at:
            self.latest = source
        self.failed = False

    def merge(self, result, now, stations):
        source = self.latest
        updated_at = source.updated_at.isoformat() if source else None
        status = "waiting"
        if self.failed:
            status = "error"
        elif source is not None:
            status = "stale" if now - source.updated_at > MAX_AGE else ("fresh" if source.trains else "empty")

        overrides = []
        if status == "fresh":
            line, color = LINES["BL"]
            for index, train in enumerate(source.trains):
                try:
                    points = [stations[code] for code in train.stations]
                except KeyError:
                    status = "error"
                    break
                segment = len(points) == 2
                name = " → ".join(point["name"] for point in points)
                coordinates = ([sum(axis) / 2 for axis in zip(*(point["position"] for point in points))]
                               if segment else points[0]["position"])
                label = f"北捷動態｜{name}（區段中點推估）" if segment else f"北捷動態｜{name}站"
                if segment:
                    origin, destination = (point["position"] for point in points)
                else:
                    station_index = STATIONS.index(train.stations[0])
                    step = -1 if train.direction == "0" else 1
                    next_index = station_index + step
                    if points[0]["name"] != train.terminal and 0 <= next_index < len(STATIONS):
                        origin, destination = coordinates, stations.get(STATIONS[next_index], {}).get("position")
                    else:
                        previous_index = station_index - step
                        previous = stations.get(STATIONS[previous_index], {}) if 0 <= previous_index < len(STATIONS) else {}
                        origin, destination = previous.get("position"), coordinates
                overrides.append({"id": f"webcorner/BL/{index}", "line_id": "BL", "line": line, "color": color,
                                  "direction": train.direction, "terminal": train.terminal, "label": label,
                                  "heading": segment_heading(origin, destination),
                                  "position_kind": "segment" if segment else "station", "coordinates": coordinates})
        result["webcorner"] = {"BL": {"status": status, "updated_at": updated_at}}
        if status in {"fresh", "empty"}:
            result["trains"] = [train for train in result["trains"] if train["line_id"] != "BL"] + overrides
            result["status"] = "ok"
        return result
