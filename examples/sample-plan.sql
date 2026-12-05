-- Synthetic example: three sessions for one week. Replace the user id and dates.
-- `structure` format: see docs/claude-project-instructions.md.
INSERT INTO planned_workouts
  (user_id, planned_date, sport, title, description, status, structure)
SELECT u.id, d.planned_date, 'running', d.title, d.description, 'planned', d.structure::jsonb
FROM (SELECT id FROM users ORDER BY id LIMIT 1) u,
(VALUES
  (current_date + 1, 'Easy run', 'Conversational pace, flat.',
   '{"steps":[{"type":"run","duration_min":45,"target_hr_zone":2}]}'),
  (current_date + 3, '6 x 1 km intervals', 'Warm up, 6 repetitions, cool down.',
   '{"steps":[{"type":"warmup","duration_min":15},
              {"type":"repeat","times":6,"steps":[
                {"type":"interval","distance_m":1000,"target_pace":"4:05-4:15"},
                {"type":"recovery","duration_min":2}]},
              {"type":"cooldown","duration_min":10}]}'),
  (current_date + 6, 'Long run', 'Steady, last 20 minutes a bit faster.',
   '{"steps":[{"type":"run","duration_min":90,"target_hr_zone":2},
              {"type":"run","duration_min":20,"target_hr_zone":3}]}')
) AS d(planned_date, title, description, structure);
