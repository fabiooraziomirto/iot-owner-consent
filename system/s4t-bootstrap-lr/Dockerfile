FROM docker.io/mdslab/lrod@sha256:ced3d53c277b0f71d7d26eb980b84f4cf40c8c4b9360aa4a7b2c41bbf1fc66e7
USER root
RUN pip3 install --no-cache-dir 'web3==5.31.3' 'PyNaCl==1.5.0' 'requests==2.28.2'
COPY s4t-bootstrap-agent/agent.py /opt/s4t/bootstrap-agent.py
COPY s4t-bootstrap-lr/entrypoint.sh /opt/s4t/entrypoint.sh
RUN chmod 755 /opt/s4t/entrypoint.sh
ENTRYPOINT ["/opt/s4t/entrypoint.sh"]
