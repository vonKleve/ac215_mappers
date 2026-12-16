# Scaling on GKE

Milestone 5 asks for a manual scaling demonstration. `frontend` runs a fixed 2 pods and has no
autoscaler, so we scaled it by hand from 2 to 4 pods and back to 2. `app` has a HorizontalPodAutoscaler
(1 to 4 pods when the pods' average CPU passes 60% of their request), which would undo a manual change,
so it is shown as configured. Run on 2026-12-15 against the live cluster.

Sign in to the cluster:

```bash
gcloud container clusters get-credentials map --region us-east1 --project ac215-map
```

## Before: 2 frontend pods

```
$ kubectl -n map get deploy,hpa
NAME                       READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/app        1/1     1            1           7d3h
deployment.apps/frontend   2/2     2            2           7d3h

NAME                                      REFERENCE        TARGETS       MINPODS   MAXPODS   REPLICAS   AGE
horizontalpodautoscaler.autoscaling/app   Deployment/app   cpu: 0%/60%   1         4         1          6d6h
```

## Scale up to 4

```
$ kubectl -n map scale deploy/frontend --replicas=4
deployment.apps/frontend scaled

$ kubectl -n map get pods
NAME                        READY   STATUS    RESTARTS   AGE
app-6dc4b74f64-qk8dx        1/1     Running   0          2d8h
frontend-85d8f6ff5f-4g27z   1/1     Running   0          2d8h
frontend-85d8f6ff5f-kvhxs   0/1     Pending   0          7s
frontend-85d8f6ff5f-m56kz   1/1     Running   0          2d8h
frontend-85d8f6ff5f-n64p6   0/1     Pending   0          7s

$ kubectl -n map get pods
NAME                        READY   STATUS    RESTARTS   AGE
app-6dc4b74f64-qk8dx        1/1     Running   0          2d8h
frontend-85d8f6ff5f-4g27z   1/1     Running   0          2d8h
frontend-85d8f6ff5f-kvhxs   1/1     Running   0          15s
frontend-85d8f6ff5f-m56kz   1/1     Running   0          2d8h
frontend-85d8f6ff5f-n64p6   1/1     Running   0          15s
```

The two new pods were Pending for a few seconds while Autopilot placed them, then Running.

## Scale back down to 2

```
$ kubectl -n map scale deploy/frontend --replicas=2
deployment.apps/frontend scaled

$ kubectl -n map get deploy,hpa
NAME                       READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/app        1/1     1            1           7d3h
deployment.apps/frontend   2/2     2            2           7d3h

NAME                                      REFERENCE        TARGETS       MINPODS   MAXPODS   REPLICAS   AGE
horizontalpodautoscaler.autoscaling/app   Deployment/app   cpu: 0%/60%   1         4         1          6d6h
```

![The same commands in PowerShell](images/kubectl-scale-frontend.png)

CD's `pulumi up` also sets `frontend` back to 2 pods on the next deployment, so a manual change never
outlives the next merge.
