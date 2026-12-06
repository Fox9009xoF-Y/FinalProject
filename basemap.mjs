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

export function setBasemap(map, source, dark) {
  const raster = source !== "openfreemap";
  const darkRaster = raster && dark;
  map.setPaintProperty("background", "background-color", raster && !dark ? "#e5e9e9" : "#22262b");

  for (const layer of map.getStyle().layers) {
    if (["openfreemap", "emap", "photo2"].includes(layer.source)) {
      map.setLayoutProperty(layer.id, "visibility", layer.source === source ? "visible" : "none");
    }
  }

  if (raster) {
    map.setPaintProperty(source, "raster-brightness-max", darkRaster ? 0.56 : 1);
    map.setPaintProperty(source, "raster-saturation", darkRaster ? -0.7 : 0);
    map.setPaintProperty(source, "raster-contrast", darkRaster ? 0.13 : 0);
  }
}
