//! CPython's Mersenne Twister, restricted to the integer draws scripts can make.

const N: usize = 624;
const M: usize = 397;

/// `random.Random.getstate()[1]`: 624 words and the read position.
#[derive(Clone)]
pub struct Twister {
    words: [u32; N],
    at: usize,
}

impl Twister {
    pub fn load(state: &[u32]) -> Option<Self> {
        if state.len() != N + 1 || state[N] as usize > N {
            return None;
        }
        let mut words = [0; N];
        words.copy_from_slice(&state[..N]);
        Some(Self { words, at: state[N] as usize })
    }

    pub fn store(&self, out: &mut Vec<i64>) {
        out.extend(self.words.iter().map(|&w| i64::from(w)));
        out.push(self.at as i64);
    }

    fn next(&mut self) -> u32 {
        if self.at >= N {
            for i in 0..N {
                let y = (self.words[i] & 0x8000_0000) | (self.words[(i + 1) % N] & 0x7fff_ffff);
                let odd = if y & 1 == 1 { 0x9908_b0df } else { 0 };
                self.words[i] = self.words[(i + M) % N] ^ (y >> 1) ^ odd;
            }
            self.at = 0;
        }
        let mut y = self.words[self.at];
        self.at += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c_5680;
        y ^= (y << 15) & 0xefc6_0000;
        y ^ (y >> 18)
    }

    /// `Random._randbelow(n)` for `1 <= n < 2**32`: rejection sampling on the top bits.
    pub fn below(&mut self, n: u32) -> u32 {
        debug_assert!(n > 0);
        let shift = n.leading_zeros();
        loop {
            let draw = self.next() >> shift;
            if draw < n {
                return draw;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `init_genrand(5489)`, the published reference seed of MT19937.
    fn reference() -> Twister {
        let mut words = [0u32; N];
        words[0] = 5489;
        for i in 1..N {
            let prev = words[i - 1];
            words[i] = 1_812_433_253u32.wrapping_mul(prev ^ (prev >> 30)).wrapping_add(i as u32);
        }
        Twister { words, at: N }
    }

    #[test]
    fn matches_the_published_sequence() {
        let mut rng = reference();
        assert_eq!(rng.next(), 3_499_211_612);
        for _ in 1..9_999 {
            rng.next();
        }
        assert_eq!(rng.next(), 4_123_659_995); // the 10000th output
    }

    #[test]
    fn state_round_trips_and_bad_states_are_refused() {
        let mut rng = reference();
        rng.below(1000);
        let mut raw = Vec::new();
        rng.store(&mut raw);
        let words: Vec<u32> = raw.iter().map(|&w| w as u32).collect();
        let mut copy = Twister::load(&words).unwrap();
        for n in [1, 2, 3, 1000, 1 << 31, u32::MAX] {
            assert_eq!(copy.below(n), rng.below(n));
        }
        assert!(Twister::load(&words[..N]).is_none());
        let mut bad = words;
        bad[N] = 625;
        assert!(Twister::load(&bad).is_none());
    }
}
