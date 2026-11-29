from django.conf import settings


def service(request):
    return {"service_role": settings.SERVICE_ROLE}
