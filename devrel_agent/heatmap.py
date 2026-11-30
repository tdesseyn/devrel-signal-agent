"""City heat map of where ICP builders and events are, rendered with folium (Leaflet)."""
import html

import folium
from folium.plugins import HeatMap


def build(points, path, title):
    """points: list of {city, lat, lon, kind, weight}. Aggregated per city; no individuals shown."""
    cities = {}
    for p in points:
        c = cities.setdefault(p["city"], {"lat": p["lat"], "lon": p["lon"], "builders": 0, "events": 0,
                                         "weight": 0.0, "event_names": []})
        if p["kind"] == "event":
            c["events"] += 1
            c["event_names"].append(p.get("label", ""))
        else:
            c["builders"] += 1
        c["weight"] += p["weight"]

    m = folium.Map(location=[30, -20], zoom_start=2, tiles="OpenStreetMap")
    HeatMap([[c["lat"], c["lon"], c["weight"]] for c in cities.values()],
            radius=28, blur=22, min_opacity=0.35).add_to(m)
    for name, c in cities.items():
        evs = "".join(f"<li>{html.escape(e)}</li>" for e in c["event_names"][:5])
        popup = (f"<b>{html.escape(name)}</b><br>builder signals: {c['builders']}<br>"
                 f"upcoming events: {c['events']}" + (f"<ul>{evs}</ul>" if evs else ""))
        folium.CircleMarker([c["lat"], c["lon"]], radius=3 + min(12, c["weight"]),
                            color="#1f4e79", fill=True, fill_opacity=0.7,
                            popup=folium.Popup(popup, max_width=300)).add_to(m)
    m.get_root().html.add_child(folium.Element(
        f'<div style="position:fixed;top:12px;left:60px;z-index:9999;background:white;padding:8px 12px;'
        f'border-radius:6px;font:14px sans-serif;box-shadow:0 1px 4px rgba(0,0,0,.3)">'
        f'<b>{html.escape(title)}</b><br><span style="font-size:12px">GitHub public locations + upcoming '
        f'events. Aggregated by city, no individuals.</span></div>'))
    m.save(path)
    ranked = sorted(cities.items(), key=lambda kv: -kv[1]["weight"])
    return [{"city": k, "builders": v["builders"], "events": v["events"], "weight": round(v["weight"], 1)}
            for k, v in ranked]
