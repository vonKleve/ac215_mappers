"""The Tier 1 evaluation pipeline on Vertex AI Pipelines.

    __main__.py  the pipeline definition, and the commands that compile it and start a run
    steps.py     the four steps, run in the evaluation image (evaluation/Dockerfile)
    gcp.py       the Google Cloud calls of the steps and of `submit`, over REST
"""
