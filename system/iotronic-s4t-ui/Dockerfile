FROM mdslab/iotronic-ui:latest

# The upstream image retains the IoTronic Horizon source tree.  Installing the panel there keeps
# the standard Horizon navigation, Keystone session and existing IoTronic panels intact.
# Horizon loads `iotronic_ui` from the installed Python package, not the retained build checkout.
COPY s4t_horizon /usr/local/lib/python2.7/dist-packages/iotronic_ui/iot/s4t
COPY enabled/_6060_iot_s4t_panel.py /usr/share/openstack-dashboard/openstack_dashboard/local/enabled/_6060_iot_s4t_panel.py
