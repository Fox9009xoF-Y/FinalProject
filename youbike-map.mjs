const SOURCE = "youbike";
const SNAPSHOT = new URL("./data/youbike-runtime/stations.geojson", import.meta.url);
const MAX_AGE = 600_000;

export function stationSummary(station, now = Date.now()) {
  const name = `${station.city}｜${station.station_name || station.station_id}`;
  const times = [Date.parse(station.captured_at), Date.parse(station.source_updated_at)];
  if (times.some(time => !Number.isFinite(time) || time > now)) return `${name}｜更新時間未知`;
  if (times.some(time => now - time > MAX_AGE)) return `${name}｜資料已過期`;
  if (station.is_active !== true) return `${name}｜${station.is_active === false ? "暫停營運" : "營運狀態未知"}`;
  return `${name}｜可借 ${station.bikes_available ?? "未知"}｜可還${station.docks_available == null ? "未知" : ` ${station.docks_available}`}`;
}

export function installYouBike(map, fetcher = globalThis.fetch) {
  map.addSource(SOURCE, { type: "geojson", data: { type: "FeatureCollection", features: [] } });
  map.addLayer({
    id: SOURCE, source: SOURCE, type: "circle",
    paint: { "circle-radius": 5, "circle-color": "#087b70", "circle-stroke-color": "#fff", "circle-stroke-width": 1.5 },
  });

  return async function refresh() {
    const response = await fetcher(SNAPSHOT, { cache: "no-store" });
    if (!response.ok) throw new Error(`YouBike HTTP ${response.status}`);
    const data = await response.json();
    if (data.type !== "FeatureCollection" || !Array.isArray(data.features)) {
      throw new Error("YouBike 快照格式錯誤");
    }
    map.getSource(SOURCE).setData(data);
    return data;
  };
}

export function bindYouBike(map, maplibre, status) {
  const refresh = installYouBike(map);
  const popup = new maplibre.Popup();
  map.on("click", SOURCE, ({ features }) => {
    const station = features?.[0];
    if (station) popup.setLngLat(station.geometry.coordinates).setText(stationSummary(station.properties)).addTo(map);
  });

  async function update() {
    try {
      const data = await refresh();
      popup.remove();
      status.textContent = ["Taipei", "NewTaipei"].map(city => {
        const label = city === "Taipei" ? "臺北" : "新北";
        const entry = data.cities?.[city];
        const age = Date.now() - Date.parse(entry?.captured_at);
        if (!entry || !Number.isFinite(age) || age < 0) return `${label}待擷取`;
        return `${label} ${entry.station_count} 站${age > MAX_AGE ? "（資料過期）" : ""}`;
      }).join("｜");
    } catch {
      status.textContent = "YouBike 資料未更新";
    }
  }
  update();
  setInterval(update, 60_000);
}
