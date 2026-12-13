export function createMap(maplibre) {
  const map = new maplibre.Map({
    container: "map",
    style: new URL("./basemap.style.json", import.meta.url).href,
    scrollZoom: true,
    dragPan: true,
    locale: { "NavigationControl.ZoomIn": "放大", "NavigationControl.ZoomOut": "縮小" },
  });
  map.addControl(new maplibre.NavigationControl({ showZoom: true, showCompass: false }), "bottom-right");
  return map;
}

export { bindBasemapControls, setBasemap } from "./frontend/basemap.mjs";
