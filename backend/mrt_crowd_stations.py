"""板南線官方嵌入頁的車站級擁擠觀測。"""

from datetime import timedelta

from .mrt_webcorner import RenderedMetroBrowser, STATIONS


CROWD_BL_URL = "https://citydashboard.taipei/embed/79/taipei"
OBSERVATION_WINDOW = timedelta(seconds=120)
RENDERED_CROWD_BL = r"""() => {
  if (![...document.querySelectorAll('h3')].some(h => h.innerText.includes('板南線擁擠程度'))) return null;
  const levels = ['舒適', '普通', '略多', '人多'];
  const colors = new Map();
  for (const item of document.querySelectorAll('.metrochart-legend-item')) {
    const swatch = item.querySelector('.metrochart-legend-swatch');
    const level = levels.indexOf(item.innerText.trim()) + 1;
    if (swatch && level) colors.set(getComputedStyle(swatch).backgroundColor, level);
  }
  if (colors.size !== levels.length) return null;
  const rows = Object.create(null);
  for (const row of document.querySelectorAll('.metrochart-block:has(> h5)')) {
    const tag = row.querySelector(':scope > .metrochart-block-tag');
    const code = tag?.innerText.replace(/\s/g, '');
    if (!code || !row.querySelector('h5').innerText.trim() || Object.hasOwn(rows, code)) return null;
    rows[code] = [...row.querySelectorAll(':scope > .metrocardensity')].map(group =>
      [...group.querySelectorAll('.metrocardensity-item')].map((car, index) =>
        car.innerText.trim() === String(index + 1) ? colors.get(getComputedStyle(car).backgroundColor) ?? null : null));
  }
  return rows;
}"""


class CrowdStationBrowser(RenderedMetroBrowser):
    def __init__(self):
        super().__init__(CROWD_BL_URL, ".metrochart-block h5", RENDERED_CROWD_BL,
                         ready_index=len(STATIONS) - 1)


class CrowdStationCache:
    def __init__(self, collector):
        self.collector = collector
        self.rows = {}
        self.last_read_at = None
        self.failed = False

    async def refresh(self, clock):
        raw = await self.collector()
        if not isinstance(raw, dict) or raw.keys() != set(STATIONS):
            raise ValueError("擁擠元件未顯示完整的板南線站碼")
        now = clock()
        rows = {}
        for code, groups in raw.items():
            if len(groups) != 2 or any(len(g) not in (0, 6) or any(
                    type(level) is not int or not 1 <= level <= 4 for level in g) for g in groups):
                raise ValueError(f"{code} 的車廂色塊無法辨識")
            if any(groups):
                values = tuple(tuple(group) for group in groups)
                prior = self.rows.get(code)
                rows[code] = prior if prior and prior[0] == values else (values, now)
        self.rows = rows
        self.last_read_at = now
        self.failed = False

    def snapshot(self, now, stations):
        recent = []
        if self.failed:
            status = "error"
        elif self.last_read_at is None:
            status = "waiting"
        elif now - self.last_read_at > OBSERVATION_WINDOW:
            status = "stale"
        else:
            for code, (_, observed_at) in self.rows.items():
                if code in stations and timedelta(0) <= now - observed_at <= OBSERVATION_WINDOW:
                    station = stations[code]
                    recent.append({"code": code, "name": station["name"], "coordinates": station["position"],
                                   "observed_at": observed_at.isoformat()})
            status = "observed" if recent else "stale" if self.rows else "empty"
        return {"status": status, "source_at": None, "stations": recent}
