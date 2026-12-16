{{- define "ail.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "ail.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 50 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 50 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 50 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Labels of a component: include "ail.labels" (dict "root" . "component" "web") */}}
{{- define "ail.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "ail.selectorLabels" . }}
app.kubernetes.io/version: {{ .root.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
app.kubernetes.io/part-of: ail-platform
{{- with .root.Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{- define "ail.selectorLabels" -}}
app.kubernetes.io/name: {{ include "ail.name" .root | quote }}
app.kubernetes.io/instance: {{ .root.Release.Name | quote }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/* A digest wins over the tag. An image of this repository defaults to appVersion. */}}
{{- define "ail.image" -}}
{{- if .image.digest -}}
{{- printf "%s@%s" .image.repository .image.digest -}}
{{- else -}}
{{- printf "%s:%s" .image.repository (toString (default .root.Chart.AppVersion .image.tag)) -}}
{{- end -}}
{{- end -}}

{{/* Settings shared by every pod. */}}
{{- define "ail.podCommon" -}}
automountServiceAccountToken: false
enableServiceLinks: false
serviceAccountName: {{ default (include "ail.fullname" .) .Values.serviceAccount.name }}
{{- with .Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
securityContext:
  {{- toYaml .Values.podSecurityContext | nindent 2 }}
{{- with .Values.priorityClassName }}
priorityClassName: {{ . }}
{{- end }}
{{- with .Values.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "ail.secretName" -}}
{{- default (include "ail.fullname" .) .Values.secret.existingSecret -}}
{{- end -}}

{{/* Writes core.cfg and kvrocks.conf: the same ones in every pod that shares the Secret. */}}
{{- define "ail.genConfig" -}}
- name: gen-config
  image: {{ include "ail.image" (dict "root" . "image" .Values.image) }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  args: ["gen-config", "/config"]
  securityContext:
    {{- toYaml .Values.securityContext | nindent 4 }}
  env:
    - name: AIL_SECRET
      valueFrom:
        secretKeyRef: {name: {{ include "ail.secretName" . }}, key: ail-secret}
    - name: AIL_VALKEY_HOST
      value: {{ include "ail.fullname" . }}-valkey
    - name: AIL_KVROCKS_HOST
      value: {{ include "ail.fullname" . }}-kvrocks
    {{- if .Values.meilisearch.enabled }}
    - name: AIL_MEILISEARCH_URL
      value: http://{{ include "ail.fullname" . }}-meilisearch:7700
    - name: AIL_MEILISEARCH_KEY
      valueFrom:
        secretKeyRef: {name: {{ include "ail.secretName" . }}, key: meilisearch-key}
    {{- end }}
    {{- with .Values.dns }}
    - name: AIL_DNS
      value: {{ . | quote }}
    {{- end }}
    {{- if .Values.config }}
    - name: AIL_CONFIG_OVERRIDES
      value: /overrides/core.cfg
    {{- end }}
  resources:
    requests: {cpu: 50m, memory: 64Mi}
    limits: {memory: 256Mi}
  volumeMounts:
    - {name: config, mountPath: /config}
    - {name: tmp, mountPath: /tmp}
    {{- if .Values.config }}
    - {name: overrides, mountPath: /overrides, readOnly: true}
    {{- end }}
{{- end -}}

{{- define "ail.configVolumes" -}}
- name: config
  emptyDir: {medium: Memory, sizeLimit: 1Mi}
- name: tmp
  emptyDir: {}
{{- if .Values.config }}
- name: overrides
  configMap: {name: {{ include "ail.fullname" . }}}
{{- end }}
{{- end -}}

{{/* volumeClaimTemplates of a component: include "ail.claim" (dict "root" . "persistence" .Values.kvrocks.persistence) */}}
{{- define "ail.claim" -}}
volumeClaimTemplates:
  - metadata:
      name: data
    spec:
      accessModes: [ReadWriteOnce]
      {{- with default .root.Values.global.storageClass .persistence.storageClass }}
      storageClassName: {{ . | quote }}
      {{- end }}
      resources:
        requests:
          storage: {{ .persistence.size }}
{{- end -}}
