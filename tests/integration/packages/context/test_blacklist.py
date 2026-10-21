from aichiver.crawl.blacklist import ApexBlacklist
from aichiver.db.models import ApexBlacklistEntry, ApexDomain, SiteAiPackage


def test_live_blacklist_covers_subdomains_and_changes_without_rebuilding_reader(postgres_session_factory):
    sessions = postgres_session_factory
    with sessions.begin() as db:
        db.add(SiteAiPackage(id=0))
        db.flush()
        db.add_all([ApexDomain(id=101, apex_hostname="blocked.com"),
                    ApexDomain(id=102, apex_hostname="other.co.uk")])
    with sessions() as db:
        blacklist = ApexBlacklist(db)
        assert not blacklist.matches("https://deep.blocked.com/path")
        with sessions.begin() as writer:
            writer.add_all([ApexBlacklistEntry(apex_domain_id=101), ApexBlacklistEntry(apex_domain_id=102)])
        assert blacklist.matches("https://blocked.com/")
        assert blacklist.matches("https://deep.blocked.com/path")
        assert blacklist.matches("http://a.b.other.co.uk/path")
        assert not blacklist.matches("https://notblocked.com/")
        assert not blacklist.matches("https://blocked.com.evil.net/")
        with sessions.begin() as writer:
            writer.delete(writer.get(ApexBlacklistEntry, 101))
        assert not blacklist.matches("https://deep.blocked.com/path")
