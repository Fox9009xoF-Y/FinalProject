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

export function bindBasemapControls(map, selection, theme) {
  let dark = false;
  const refresh = () => {
    setBasemap(map, selection.value, dark);
    theme.hidden = selection.value === "openfreemap";
    theme.textContent = dark ? "切換淺色" : "切換深色";
  };

  selection.addEventListener("change", refresh);
  theme.addEventListener("click", () => {
    dark = !dark;
    refresh();
  });
  selection.disabled = false;
  theme.disabled = false;
  refresh();
}
