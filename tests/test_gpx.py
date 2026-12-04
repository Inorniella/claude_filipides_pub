"""GPX reading. No network or database."""
import pytest

from filipides.gpx import GpxError, haversine_m, parse_gpx


def make_gpx(points, name="Test Hill", kind="trk"):
    if kind == "trk":
        body = "<trk><name>{}</name><trkseg>{}</trkseg></trk>"
        pt = '<trkpt lat="{}" lon="{}"><ele>{}</ele></trkpt>'
    else:
        body = "<rte><name>{}</name>{}</rte>"
        pt = '<rtept lat="{}" lon="{}"><ele>{}</ele></rtept>'
    pts = "".join(pt.format(*p) for p in points)
    return ('<?xml version="1.0"?><gpx version="1.1" creator="test" '
            'xmlns="http://www.topografix.com/GPX/1/1">' + body.format(name, pts) + "</gpx>")


def test_distance_and_elevation():
    # About 1.11 km per 0.01º of latitude; a 100 m climb with 1 m of noise and a 40 m descent.
    pts = [(46.00, 7.00, 10), (46.01, 7.00, 11), (46.02, 7.00, 110), (46.03, 7.00, 109), (46.04, 7.00, 70)]
    s = parse_gpx(make_gpx(pts))
    assert s.name == "Test Hill" and s.points == 5
    assert s.distance_km == pytest.approx(4.45, abs=0.02)
    assert s.elevation_gain_m == pytest.approx(100, abs=1)
    assert s.elevation_loss_m == pytest.approx(40, abs=1)
    assert (s.start_lat, s.start_lon) == (46.00, 7.00)


def test_route_points_and_no_elevation():
    gpx = ('<gpx xmlns="http://www.topografix.com/GPX/1/0"><rte>'
           '<rtept lat="46.0" lon="7.0"/><rtept lat="46.0" lon="7.01"/></rte></gpx>')
    s = parse_gpx(gpx)
    assert s.points == 2 and s.elevation_gain_m is None and s.name is None


def test_haversine():
    assert haversine_m(46.0, 7.0, 47.0, 7.0) == pytest.approx(111_195, rel=1e-3)


@pytest.mark.parametrize("content", ["not xml", "<kml></kml>",
                                     '<gpx><trk><trkseg><trkpt lat="1" lon="1"/></trkseg></trk></gpx>'])
def test_invalid(content):
    with pytest.raises(GpxError):
        parse_gpx(content)
