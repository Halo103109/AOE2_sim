//! Searches of the built-in settlement policy, on data its own `View` already holds.
//!
//! Python compares `math.dist` results. Distances here can differ in the last
//! bits, so a comparison closer than [`EPS`] is never decided natively: it is
//! passed on as uncertain and settled by the caller.

pub const EPS: f64 = 1e-9;
/// Coordinates and radii beyond this would weaken the error bound.
pub const RANGE: f64 = 1e6;

fn length(dx: f64, dy: f64) -> f64 {
    (dx * dx + dy * dy).sqrt()
}

/// `Some(answer)` for `a < b`, or `None` when it is too close to call.
fn less(a: f64, b: f64) -> Option<bool> {
    if (a - b).abs() <= EPS { None } else { Some(a < b) }
}

pub struct Site<'a> {
    pub buildable: &'a [u8],
    /// Land passability, only for buildings on water that need a shore.
    pub shore: Option<&'a [u8]>,
    pub width: i64,
    pub height: i64,
    pub occupied: &'a [i32],
    pub margin: &'a [i32],
    pub facing: i64,
    pub origin: i64,
    pub row: i64,
    pub radius: i64,
    pub size: [i64; 2],
    pub center: [f64; 2],
    pub danger: f64,
    pub enemies: &'a [f64],
    /// Width of the building, only when fixed fire has to be avoided.
    pub exposure: f64,
    pub defenses: &'a [f64],
}

fn cells(pairs: &[i32], width: i64, height: i64) -> Vec<bool> {
    let mut grid = vec![false; (width * height) as usize];
    for p in pairs.chunks_exact(2) {
        let (x, y) = (i64::from(p[0]), i64::from(p[1]));
        if (0..width).contains(&x) && (0..height).contains(&y) {
            grid[(y * width + x) as usize] = true;
        }
    }
    grid
}

impl Site<'_> {
    /// Rows `[x, y, uncertain]` in search order. The best legal point is among them.
    pub fn search(&self) -> Vec<[f64; 3]> {
        let taken = cells(self.occupied, self.width, self.height);
        let margin = cells(self.margin, self.width, self.height);
        let [w, h] = self.size;
        let shift = [(w % 2) as f64 / 2.0, (h % 2) as f64 / 2.0];
        let mut found: Vec<(f64, [f64; 3])> = Vec::new();
        let mut best = f64::INFINITY;
        for i in self.origin - self.radius..=self.origin + self.radius {
            for j in self.row - self.radius..=self.row + self.radius {
                let x = (i as f64 + shift[0]) * self.facing as f64;
                let y = j as f64 + shift[1];
                // Both edges are whole tiles by construction.
                let (left, top) = ((x - w as f64 / 2.0) as i64, (y - h as f64 / 2.0) as i64);
                if left < 0 || top < 0 || left + w > self.width || top + h > self.height {
                    continue;
                }
                let mut tiles = (top..top + h)
                    .flat_map(|ty| (left..left + w).map(move |tx| (tx, ty)));
                let at = |(tx, ty): (i64, i64)| (ty * self.width + tx) as usize;
                if tiles.clone().any(|t| taken[at(t)] || self.buildable[at(t)] == 0) {
                    continue;
                }
                if let Some(land) = self.shore {
                    let dry = |tx: i64, ty: i64| {
                        (0..self.width).contains(&tx) && (0..self.height).contains(&ty) && land[at((tx, ty))] == 1
                    };
                    if !tiles.clone().any(|(tx, ty)| {
                        dry(tx + 1, ty) || dry(tx - 1, ty) || dry(tx, ty + 1) || dry(tx, ty - 1)
                    }) {
                        continue;
                    }
                }
                let Some(unsure) = self.threat(x, y) else { continue };
                let near = tiles.any(|t| margin[at(t)]);
                let score = length(x - self.center[0], y - self.center[1]) + if near { 6.0 } else { 0.0 };
                if score <= best + EPS {
                    found.push((score, [x, y, f64::from(u8::from(unsure))]));
                    if !unsure {
                        best = best.min(score);
                    }
                }
            }
        }
        found.into_iter().filter(|(score, _)| *score <= best + EPS).map(|(_, row)| row).collect()
    }

    /// `None` if certainly under threat, otherwise whether a rule was too close to call.
    fn threat(&self, x: f64, y: f64) -> Option<bool> {
        let mut unsure = false;
        for d in self.defenses.chunks_exact(4) {
            let edges = (d[2] + self.exposure) / 2.0;
            let dx = ((x - d[0]).abs() - edges).max(0.0);
            let dy = ((y - d[1]).abs() - edges).max(0.0);
            match less(d[3], length(dx, dy)) {
                None => unsure = true,
                Some(false) => return None,
                Some(true) => {}
            }
        }
        for e in self.enemies.chunks_exact(2) {
            match less(length(x - e[0], y - e[1]), self.danger) {
                None => unsure = true,
                Some(true) => return None,
                Some(false) => {}
            }
        }
        Some(unsure)
    }
}

/// Fill open positions one at a time by weight per worker. Ties go to the first kind.
/// Returns the counts and the kinds in the order in which they were first chosen.
pub fn quotas(weights: &[f64], capacity: &[i64], held: &[i64], count: i64, wood: i64) -> (Vec<i64>, Vec<i64>) {
    let mut quota = vec![0i64; weights.len()];
    let mut order = Vec::new();
    quota[1] = count.min(capacity[1]).min((wood - held[1]).max(0));
    for _ in 0..count - quota[1] {
        let mut best: Option<(usize, f64)> = None;
        for k in 0..weights.len() {
            if weights[k] != 0.0 && quota[k] < capacity[k] {
                let share = weights[k] / (held[k] + quota[k] + 1) as f64;
                if best.map_or(true, |(_, b)| share > b) {
                    best = Some((k, share));
                }
            }
        }
        let Some((k, _)) = best else { break };
        if !order.contains(&(k as i64)) {
            order.push(k as i64);
        }
        quota[k] += 1;
    }
    (quota, order)
}

pub const UNIT: usize = 6;
pub const RIVAL: usize = 7;

/// Attack target per unit: an index, -1 for none, or -2 when it is too close to call.
pub fn targets(units: &[f64], rivals: &[f64]) -> Vec<i64> {
    units.chunks_exact(UNIT).map(|u| target(u, rivals).unwrap_or(-2)).collect()
}

struct Choice { index: i64, class: [bool; 3], d: f64, offset: [f64; 2], hp: f64, tied: bool }

fn target(u: &[f64], rivals: &[f64]) -> Option<i64> {
    let [x, y, reach, sight, medium, siege] = *<&[f64; UNIT]>::try_from(u).ok()?;
    let mut best: Option<Choice> = None;
    for (index, r) in rivals.chunks_exact(RIVAL).enumerate() {
        let offset = [(r[0] - x).abs(), (r[1] - y).abs()];
        let d = length(offset[0], offset[1]);
        if r[3] != medium && (reach < 2.0 || less(reach + 1.0, d)?) {
            continue;
        }
        let building = r[4] != 0.0;
        let class = if siege != 0.0 {
            [!building, r[5] == 0.0, r[6] == 0.0]
        } else {
            [less(sight + 1.0, d)?, building, false]
        };
        let new = Choice { index: index as i64, class, d, offset, hp: r[2], tied: false };
        let Some(old) = best.as_mut() else { best = Some(new); continue };
        if class != old.class {
            if class < old.class {
                best = Some(new);
            }
        } else if offset == old.offset {
            if new.hp < old.hp {
                *old = Choice { tied: old.tied, ..new };
            }
        } else if d < old.d - EPS {
            best = Some(new);
        } else if d <= old.d + EPS {
            old.tied = true;
            old.d = old.d.min(d);
        }
    }
    match best {
        None => Some(-1),
        Some(c) if c.tied => None,
        Some(c) => Some(c.index),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn open_field<'a>(buildable: &'a [u8], occupied: &'a [i32], enemies: &'a [f64]) -> Site<'a> {
        Site {
            buildable, shore: None, width: 20, height: 20, occupied, margin: &[], facing: 1, origin: 10,
            row: 10, radius: 8, size: [2, 2], center: [10.0, 10.0], danger: 5.0, enemies,
            exposure: 0.0, defenses: &[],
        }
    }

    #[test]
    fn nearest_free_site_wins_and_equal_scores_stay_in_search_order() {
        let map = vec![1u8; 400];
        assert_eq!(open_field(&map, &[], &[]).search(), vec![[10.0, 10.0, 0.0]]);
        let rows = open_field(&map, &[9, 9], &[]).search();
        assert_eq!(rows, vec![[10.0, 11.0, 0.0], [11.0, 10.0, 0.0]]);
    }

    #[test]
    fn a_threat_at_exactly_the_limit_is_uncertain() {
        let map = vec![1u8; 400];
        let rows = open_field(&map, &[], &[13.0, 14.0]).search();
        assert!(rows.contains(&[10.0, 10.0, 1.0]));
        assert!(rows.iter().any(|r| r[2] == 0.0), "a certain alternative must be listed too");
    }

    #[test]
    fn quotas_follow_weights_and_capacity() {
        let (q, order) = quotas(&[2.0, 1.0, 0.0, 0.0], &[2, 9, 9, 9], &[0; 4], 5, 0);
        assert_eq!((q, order), (vec![2, 3, 0, 0], vec![0, 1]));
        assert_eq!(quotas(&[1.0; 4], &[9; 4], &[0; 4], 0, 3).0, vec![0; 4]);
    }

    #[test]
    fn targets_leave_close_calls_open() {
        let unit = [0.0, 0.0, 1.0, 6.0, 0.0, 0.0];
        let rival = |x: f64, y: f64, hp: f64| [x, y, hp, 0.0, 0.0, 0.0, 0.0];
        let pick = |rows: &[[f64; 7]]| targets(&unit, &rows.concat())[0];
        assert_eq!(targets(&unit, &[]), vec![-1]);
        assert_eq!(pick(&[rival(3.0, 0.0, 5.0), rival(2.0, 0.0, 9.0)]), 1);
        assert_eq!(pick(&[rival(3.0, 4.0, 5.0), rival(-3.0, 4.0, 4.0)]), 1); // same offsets: health
        assert_eq!(pick(&[rival(3.0, 4.0, 5.0), rival(5.0, 0.0, 4.0)]), -2); // equal lengths
        assert_eq!(pick(&[rival(3.0, 4.0, 5.0), rival(5.0, 0.0, 4.0), rival(1.0, 0.0, 9.0)]), 2);
        assert_eq!(pick(&[rival(7.0, 0.0, 5.0)]), -2); // on the sight limit
    }
}
