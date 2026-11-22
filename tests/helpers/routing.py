"""Read persisted routing facts in tests without denormalized ORM flags."""
from sqlalchemy.orm import object_session
from aichiver.packages.routing import apex_routes, package_state


def route(apex):
    return apex_routes(object_session(apex), (apex.apex_hostname,))[apex.apex_hostname]


def state(package):
    return package_state(object_session(package), package.id)


def writer(db, package_id, *, state="generating", apex_id=None, operation="repair"):
    from tests.helpers.authoring import job_with_conversation
    job = job_with_conversation(db, target_package_id=package_id, apex_domain_id=apex_id,
                                operation=operation, state=state)
    db.add(job)
    db.flush()
    return job


def binding(db, apex_id):
    from aichiver.authoring.store import AuthoringJobRepository
    return AuthoringJobRepository(db).begin_apex_workflow(apex_id)
