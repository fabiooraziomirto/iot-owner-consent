from django.utils.translation import ugettext_lazy as _
import horizon

from iotronic_ui.iot import dashboard


class S4T(horizon.Panel):
    name = _("S4T Federation")
    slug = "s4t"


dashboard.Iot.register(S4T)
