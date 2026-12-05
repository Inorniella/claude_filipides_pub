# Sample conversation (illustrative)

**You:** How did last week go compared with the previous ones?

**Claude:** *(reads `coach.weekly_load` and `coach.acwr_daily`)* You ran 48 km, up about 20% on the previous week, and your acute/chronic ratio is at the top of the usual range. Resting HR and HRV are a bit worse than your 4-week trend, so I would not add more load this week.

**You:** Plan next week: 3 runs, one with intervals, long run on Sunday.

**Claude:** *(inserts three rows in `planned_workouts` with `status = 'planned'`)* Done: easy 45 min on Tuesday, 6 x 1 km on Thursday and a 110 min long run on Sunday. They will reach your watch on the next `push-plan` (daily, or the *Run workflow* button with `push = now`).

**You:** Move the intervals to Friday.

**Claude:** *(updates `planned_date`)* Moved. The next `push-plan` reschedules it on the watch's calendar; nothing else is touched.

The numbers above are made up; the point is the flow: Claude reads views, writes plans, and the repo takes care of the watch.
