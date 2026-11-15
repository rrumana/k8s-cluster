use std::collections::HashSet;

#[derive(Clone, Debug)]
pub struct Access {
    pub owner: u64,
    pub guild: u64,
    pub channels: HashSet<u64>,
}
impl Access {
    pub fn parse(owner: &str, guild: &str, channels: &str) -> Option<Self> {
        fn id(s: &str) -> Option<u64> {
            if s.is_empty() || !s.bytes().all(|x| x.is_ascii_digit()) {
                return None;
            }
            s.parse().ok().filter(|x| *x != 0)
        }
        let channels: HashSet<_> = channels
            .split(',')
            .map(|s| id(s.trim()))
            .collect::<Option<_>>()?;
        if channels.is_empty() {
            return None;
        }
        Some(Self {
            owner: id(owner)?,
            guild: id(guild)?,
            channels,
        })
    }
    /// DMs must also be individually allowlisted and verified as a one-to-one DM.
    pub fn permits(
        &self,
        author: u64,
        bot: bool,
        guild: Option<u64>,
        channel: u64,
        direct: bool,
        mentioned: bool,
    ) -> bool {
        !bot && author == self.owner
            && self.channels.contains(&channel)
            && match guild {
                Some(guild) => guild == self.guild && mentioned,
                None => direct,
            }
    }
}

pub enum Intent<'a> {
    Research(&'a str),
    Conversation(&'a str),
}
pub fn intent(text: &str) -> Option<Intent<'_>> {
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    match text.strip_prefix("!research") {
        Some(rest) if rest.is_empty() || rest.starts_with(char::is_whitespace) => {
            let brief = rest.trim();
            if brief.is_empty() {
                None
            } else {
                Some(Intent::Research(brief))
            }
        }
        _ => Some(Intent::Conversation(text)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_missing_non_numeric_and_unlisted_identifiers() {
        assert!(Access::parse("swimmerrcr", "123", "456").is_none());
        assert!(Access::parse("1", "2", "").is_none());
        assert!(Access::parse("1", "0", "3").is_none());
        let a = Access::parse("1", "2", "3, 4").unwrap();
        assert!(a.permits(1, false, Some(2), 3, false, true));
        assert!(!a.permits(9, false, Some(2), 3, false, true));
        assert!(!a.permits(1, true, Some(2), 3, false, true));
        assert!(!a.permits(1, false, Some(9), 3, false, true));
        assert!(!a.permits(1, false, Some(2), 9, false, true));
        assert!(!a.permits(1, false, Some(2), 3, false, false));
        assert!(!a.permits(1, false, None, 4, false, false));
        assert!(a.permits(1, false, None, 4, true, false));
    }
    #[test]
    fn research_requires_explicit_command_and_brief() {
        assert!(matches!(
            intent("!research compare sources"),
            Some(Intent::Research("compare sources"))
        ));
        assert!(intent("!research ").is_none());
        assert!(matches!(
            intent("!researcher hello"),
            Some(Intent::Conversation(_))
        ));
        assert!(matches!(
            intent("hello"),
            Some(Intent::Conversation("hello"))
        ));
    }
}
