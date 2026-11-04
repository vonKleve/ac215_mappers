# HAPI's image from Docker Hub, unchanged. src/images.py pushes it to Artifact Registry, because
# the VM has no public IP and so can't pull from Docker Hub.
ARG HAPI_VERSION
FROM docker.io/hapiproject/hapi:${HAPI_VERSION}
