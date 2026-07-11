from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage
from webarchiver.db.session import Base
from webarchiver.site_ai.execution import SiteAiExecutionService, approved_package_for_url
from webarchiver.site_ai.trial_governance import package_for_script


def _session():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, future=True)()


def _shared_zero_packages(db):
    route = CrawlerScript(
        id=0,
        script_path="/tmp/site_packages/0/0.py",
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    first = ApexDomain(apex_hostname="one.example", route_script_id=0)
    second = ApexDomain(apex_hostname="two.example", route_script_id=0)
    db.add_all([route, first, second])
    db.flush()
    first_package = SiteAiPackage(
        apex_domain_id=first.id,
        apex_hostname=first.apex_hostname,
        script_id=0,
        package_path="/tmp/review/one/0",
        status="approved",
    )
    second_package = SiteAiPackage(
        apex_domain_id=second.id,
        apex_hostname=second.apex_hostname,
        script_id=0,
        package_path="/tmp/review/two/0",
        status="approved",
    )
    db.add_all([first_package, second_package])
    db.commit()
    return first, second, first_package, second_package


def test_package_for_shared_zero_route_is_apex_scoped() -> None:
    engine, db = _session()
    try:
        first, second, first_package, second_package = _shared_zero_packages(db)

        assert package_for_script(db, apex_domain_id=first.id, script_id=0).id == first_package.id
        assert package_for_script(db, apex_domain_id=second.id, script_id=0).id == second_package.id
    finally:
        db.close()
        engine.dispose()


def test_capture_and_render_lookup_do_not_cross_apex_zero_packages() -> None:
    engine, db = _session()
    try:
        first, second, first_package, second_package = _shared_zero_packages(db)
        service = SiteAiExecutionService(
            load_script_module_fn=lambda _path: None,
            execute_with_script=lambda *_args, **_kwargs: None,
        )
        selected = []
        service.execute_package = lambda _db, **kwargs: selected.append(kwargs["package"]) or kwargs["package"]

        assert service.try_execute_route_script(db, apex=first, url="https://one.example/a") is first_package
        assert selected == [first_package]
        assert (
            approved_package_for_url(
                db,
                "https://two.example/a",
                extract_apex_domain_fn=lambda _url: "two.example",
            ).id
            == second_package.id
        )
    finally:
        db.close()
        engine.dispose()
