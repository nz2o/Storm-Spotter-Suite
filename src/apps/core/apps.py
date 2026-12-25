from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "apps.core"
    label = "core"

    def ready(self):
        from django.db.models.signals import post_delete, post_save

        from . import request_memo
        from .models import SiteSetting

        def forget(**kwargs):
            request_memo.forget(SiteSetting.MEMO)

        post_save.connect(
            forget, sender=SiteSetting, dispatch_uid="core_setting_memo_save", weak=False
        )
        post_delete.connect(
            forget, sender=SiteSetting, dispatch_uid="core_setting_memo_delete", weak=False
        )
