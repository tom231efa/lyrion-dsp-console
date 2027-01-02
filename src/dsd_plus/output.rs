//! Writing to the standard output, in the same pieces and with the same errors as the standard library of C.

use std::fs::File;
use std::io::{self, Write, stdout};
use std::os::fd::AsFd;
use std::os::unix::fs::MetadataExt;

use crate::Result;

/// 32 bits, the lowest byte first. The channels take turns.
pub type Sample = [u8; 4];

pub struct Output {
    /// A file, as the standard output of Rust takes a closed one for a good one.
    file: io::Result<File>,
    block: usize,
    pub waiting: Vec<Sample>,
}

impl Output {
    pub fn new() -> Output {
        let file = stdout().as_fd().try_clone_to_owned().map(File::from);
        let block = file.as_ref().ok().and_then(|file| file.metadata().ok()).map_or(0, |about| about.blksize());
        let block = if (8..8192).contains(&block) { block as usize } else { 8192 };
        Output { file, block: block / size_of::<Sample>(), waiting: Vec::new() }
    }

    /// Writes what is waiting, but only whole blocks. The rest waits for more, or for the end.
    pub fn write(&mut self) -> Result<()> {
        let whole = self.waiting.len() - self.waiting.len() % self.block;
        self.put(whole).map_err(|_| "write")
    }

    pub fn finish(mut self) -> Result<()> {
        self.put(self.waiting.len()).map_err(|_| "flush")
    }

    fn put(&mut self, samples: usize) -> io::Result<()> {
        if samples > 0 {
            match &mut self.file {
                Ok(file) => file.write_all(self.waiting[..samples].as_flattened())?,
                Err(why) => return Err(why.kind().into()),
            }
            self.waiting.drain(..samples);
        }
        Ok(())
    }
}
