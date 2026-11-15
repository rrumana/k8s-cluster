use std::collections::HashSet;

#[derive(Clone, Debug)]
pub struct Access {
    pub guild: u64,
    pub channels: HashSet<u64>,
    pub role: u64,
    pub dm_channels: HashSet<u64>,
    pub dm_users: HashSet<u64>,
}
impl Access {
    pub fn parse(
        guild: &str,
        channels: &str,
        role: &str,
        dm_channels: &str,
        dm_users: &str,
    ) -> Option<Self> {
        fn id(s: &str) -> Option<u64> {
            if s.is_empty() || !s.bytes().all(|x| x.is_ascii_digit()) {
                return None;
            }
            s.parse().ok().filter(|x| *x != 0)
        }
        fn ids(s: &str) -> Option<HashSet<u64>> {
            if s.trim().is_empty() {
                return Some(HashSet::new());
            }
            s.split(',').map(|v| id(v.trim())).collect()
        }
        let channels = ids(channels)?;
        let dm_channels = ids(dm_channels)?;
        let dm_users = ids(dm_users)?;
        if channels.is_empty() || dm_channels.is_empty() != dm_users.is_empty() {
            return None;
        }
        Some(Self {
            guild: id(guild)?,
            channels,
            role: id(role)?,
            dm_channels,
            dm_users,
        })
    }
    pub fn permits(
        &self,
        author: u64,
        bot: bool,
        guild: Option<u64>,
        channel: u64,
        direct: bool,
        mentioned: bool,
    ) -> bool {
        !bot && match guild {
            Some(guild) => guild == self.guild && self.channels.contains(&channel) && mentioned,
            None => {
                direct && self.dm_channels.contains(&channel) && self.dm_users.contains(&author)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn admits_only_mentioned_guild_messages_or_explicit_dm_pairs() {
        assert!(Access::parse("2", "", "5", "", "").is_none());
        assert!(Access::parse("2", "3", "5", "7", "").is_none());
        let a = Access::parse("2", "3,4", "5", "7", "8").unwrap();
        assert!(a.permits(1, false, Some(2), 3, false, true));
        assert!(a.permits(9, false, Some(2), 3, false, true));
        assert!(!a.permits(1, true, Some(2), 3, false, true));
        assert!(!a.permits(1, false, Some(9), 3, false, true));
        assert!(!a.permits(1, false, Some(2), 9, false, true));
        assert!(!a.permits(1, false, Some(2), 3, false, false));
        assert!(!a.permits(8, false, None, 7, false, true));
        assert!(!a.permits(9, false, None, 7, true, true));
        assert!(a.permits(8, false, None, 7, true, false));
        assert!(
            !Access::parse("2", "3", "5", "", "")
                .unwrap()
                .permits(8, false, None, 7, true, true)
        );
    }
}
