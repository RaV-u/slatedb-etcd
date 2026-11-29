//! A small deterministic generator for tests, so a failing seed reproduces exactly.

/// A linear congruential generator. Each seed, zero included, gives a full sequence.
pub(crate) struct Random(pub u64);

impl Random {
    /// A value below `bound`.
    pub(crate) fn next(&mut self, bound: u64) -> u64 {
        self.0 = self
            .0
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        (self.0 >> 33) % bound
    }

    /// One of `items`.
    pub(crate) fn pick<'a, T>(&mut self, items: &'a [T]) -> &'a T {
        &items[self.next(items.len() as u64) as usize]
    }
}
