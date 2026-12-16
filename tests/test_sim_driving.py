"""The pretend car's driving styles (simulator bar: Slow / Moderate / Fast / Stop)."""

from hamish.sim.world import World


def run(world, seconds, dt=0.1):
    for _ in range(int(seconds / dt)):
        world.step(dt)


def test_styles_reach_their_speeds_smoothly():
    w = World()
    w.set_style("fast")
    w.step(0.1)
    assert w.speed_mph < 1          # no jumping straight to 70
    run(w, 20)
    assert 63 <= w.speed_mph <= 73 and w.gear == "D"
    w.set_style("slow")
    run(w, 10)
    assert 14 <= w.speed_mph <= 30
    w.set_style("moderate")
    run(w, 10)
    assert 34 <= w.speed_mph <= 50


def test_stop_brakes_to_park_and_coasting_uses_no_throttle():
    w = World()
    w.set_style("fast")
    run(w, 20)
    w.set_style("stop")
    w.step(0.1)
    assert w.throttle_pct == 0      # foot off the pedal while slowing down
    run(w, 12)
    assert w.speed_mph == 0 and w.gear == "P"


def test_slow_style_stops_at_red_lights():
    w = World()
    w.set_style("slow")
    run(w, 88)                      # into the red light at 78-90 s
    assert w.speed_mph == 0
