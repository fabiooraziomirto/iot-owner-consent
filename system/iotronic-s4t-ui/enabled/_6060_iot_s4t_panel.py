PANEL = 's4t'
PANEL_DASHBOARD = 'iot'
PANEL_GROUP = 'iot'
DEFAULT_PANEL = ''
ADD_PANEL = 'iotronic_ui.iot.s4t.panel.S4T'

# The panel has server-rendered Django templates.  Horizon only adds the
# template directories of applications listed here, therefore the panel must
# be an installed app as well as a registered Horizon panel.
ADD_INSTALLED_APPS = [
    'iotronic_ui.iot.s4t',
]
