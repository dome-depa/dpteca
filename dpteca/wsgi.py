"""
WSGI config for dpteca project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.1/howto/deployment/wsgi/
"""

import os
import traceback

_ERROR_LOG = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'wsgi_error.log')

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'dpteca.settings')

try:
    from django.core.wsgi import get_wsgi_application
    application = get_wsgi_application()
except Exception:
    try:
        with open(_ERROR_LOG, 'a', encoding='utf-8') as fh:
            fh.write('WSGI import/startup failure:\n')
            fh.write(traceback.format_exc())
            fh.write('\n')
    except Exception:
        pass
    raise
