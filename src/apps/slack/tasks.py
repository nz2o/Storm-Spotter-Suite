from celery import shared_task

from . import relay
from .delivery import DeliveryError


def _retry(task, exc):
    countdown = exc.retry_after or 2**task.request.retries
    raise task.retry(exc=exc, countdown=countdown)


@shared_task(bind=True, max_retries=5)
def relay_alert(self, alert_id, expiring=False):
    try:
        return str(relay.relay_alert(alert_id, expiring=expiring))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task(bind=True, max_retries=5)
def relay_storm_report(self, report_id, corrected=False):
    try:
        return str(relay.relay_storm_report(report_id, corrected=corrected))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task(bind=True, max_retries=5)
def relay_spotter_report(self, report_id):
    try:
        return str(relay.relay_spotter_report(report_id))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task(bind=True, max_retries=5)
def refresh_spotter_post(self, report_id):
    try:
        return str(relay.refresh_spotter_post(report_id))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task(bind=True, max_retries=5)
def withdraw_spotter_post(self, report_id):
    try:
        return str(relay.withdraw_spotter_post(report_id))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task(bind=True, max_retries=5)
def restore_spotter_post(self, report_id):
    try:
        return str(relay.restore_spotter_post(report_id))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task(bind=True, max_retries=5)
def announce_report_edit(self, report_id, edit_id):
    try:
        return str(relay.announce_report_edit(report_id, edit_id))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task(bind=True, max_retries=5)
def relay_text_product(self, product_id):
    try:
        return str(relay.relay_text_product(product_id))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task(bind=True, max_retries=5)
def relay_spc_product(self, product_id):
    try:
        return str(relay.relay_spc_product(product_id))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task
def refire_alerts(alert_ids=None):
    return {k: str(v) for k, v in relay.refire_alerts(alert_ids).items()}


@shared_task
def repost_history(alert_ids):
    return {k: str(v) for k, v in relay.repost_history(alert_ids).items()}


@shared_task
def refire_spc(product_ids=None):
    return {k: str(v) for k, v in relay.refire_spc(product_ids).items()}


@shared_task
def refire_everything():
    results = relay.refire_everything()
    return {group: {k: str(v) for k, v in items.items()} for group, items in results.items()}


@shared_task
def post_all_active():
    return {str(k): str(v) for k, v in relay.post_all_active().items()}


@shared_task(bind=True, max_retries=5)
def relay_spotter_photos(self, report_id):
    try:
        return str(relay.relay_spotter_photos(report_id))
    except DeliveryError as exc:
        _retry(self, exc)


@shared_task
def delete_slack_files(file_ids):
    return relay.delete_slack_files(file_ids)


@shared_task(bind=True, max_retries=4)
def upgrade_alert_map(self, alert_id):
    """Redraw a tornado alert's Slack map with Level II velocity (relay.upgrade_alert_map).
    No Level II scan yet: try again in 45 s, a few times."""
    try:
        outcome = relay.upgrade_alert_map(alert_id)
    except DeliveryError as exc:
        _retry(self, exc)
        return None
    if outcome == "wait" and self.request.retries < self.max_retries:
        raise self.retry(countdown=45)
    return outcome


@shared_task
def purge_relay_maps():
    """Map images published for Slack by URL (webhook posts, alert cards), after 60 days."""
    from . import maps

    return maps.purge_published()
