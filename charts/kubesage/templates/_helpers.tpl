{{- define "kubesage.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "kubesage.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "kubesage.selectorLabels" -}}
app.kubernetes.io/name: {{ include "kubesage.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "kubesage.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "kubesage.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: kubesage
{{- end }}

{{- define "kubesage.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "kubesage.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{- define "kubesage.secretName" -}}
{{- if .Values.secrets.existingSecret }}
{{- .Values.secrets.existingSecret }}
{{- else if .Values.secrets.create }}
{{- include "kubesage.fullname" . }}
{{- else }}
{{- fail "secrets: set secrets.existingSecret, or secrets.create=true" }}
{{- end }}
{{- end }}

{{- define "kubesage.image" -}}
{{- $tag := default .Chart.AppVersion .Values.image.tag }}
{{- if .Values.image.digest }}
{{- printf "%s@%s" .Values.image.repository .Values.image.digest }}
{{- else }}
{{- printf "%s:%s" .Values.image.repository $tag }}
{{- end }}
{{- end }}

{{/* Comma-joined namespaces, or * for every namespace but the shared ones. */}}
{{- define "kubesage.namespaces" -}}
{{- if .Values.namespaces }}{{ join "," .Values.namespaces }}{{ else }}*{{ end }}
{{- end }}

{{/* Environment every KubeSage container shares: where metrics are, how to reach them, prices, models. */}}
{{- define "kubesage.env" -}}
{{- $secret := include "kubesage.secretName" . -}}
- name: KUBESAGE_VM_URL
  value: {{ .Values.metrics.url | quote }}
- name: KUBESAGE_TZ
  value: {{ .Values.timezone | quote }}
- name: KUBESAGE_NAMESPACE
  value: {{ include "kubesage.namespaces" . | quote }}
- name: KUBESAGE_DAYS
  value: {{ .Values.historyDays | quote }}
- name: KUBESAGE_MODE
  value: {{ .Values.mode | quote }}
- name: KUBESAGE_CONFIG_DIR
  value: /etc/kubesage/config
{{- if .Values.skusProfile }}
- name: KUBESAGE_SKUS
  value: {{ .Values.skusProfile | quote }}
{{- end }}
{{- if .Values.modelsProfile }}
- name: KUBESAGE_MODELS
  value: {{ .Values.modelsProfile | quote }}
{{- end }}
- name: {{ .Values.secrets.modelApiKeyEnv }}
  valueFrom:
    secretKeyRef: {name: {{ $secret }}, key: MODEL_API_KEY, optional: true}
{{- if .Values.metrics.auth.bearerTokenFile }}
- name: KUBESAGE_PROM_BEARER_TOKEN_FILE
  value: {{ .Values.metrics.auth.bearerTokenFile | quote }}
{{- else }}
- name: KUBESAGE_PROM_BEARER_TOKEN
  valueFrom:
    secretKeyRef: {name: {{ $secret }}, key: PROM_BEARER_TOKEN, optional: true}
{{- end }}
{{- if .Values.metrics.auth.basicAuth.username }}
- name: KUBESAGE_PROM_BASIC_AUTH_USER
  value: {{ .Values.metrics.auth.basicAuth.username | quote }}
- name: KUBESAGE_PROM_BASIC_AUTH_PASSWORD
  valueFrom:
    secretKeyRef: {name: {{ $secret }}, key: PROM_BASIC_AUTH_PASSWORD, optional: true}
{{- end }}
{{- with .Values.metrics.headers }}
- name: KUBESAGE_PROM_HEADERS
  value: {{ include "kubesage.headers" . | quote }}
{{- end }}
{{- if .Values.metrics.tls.insecureSkipVerify }}
- name: KUBESAGE_PROM_INSECURE_SKIP_VERIFY
  value: "true"
{{- end }}
{{- if .Values.metrics.tls.secretName }}
- name: KUBESAGE_PROM_CA_FILE
  value: /etc/kubesage/prom-tls/ca.crt
{{- if .Values.metrics.tls.clientCert }}
- name: KUBESAGE_PROM_CERT_FILE
  value: /etc/kubesage/prom-tls/tls.crt
- name: KUBESAGE_PROM_KEY_FILE
  value: /etc/kubesage/prom-tls/tls.key
{{- end }}
{{- end }}
{{- /* The log ring lives on the /tmp emptyDir: a container's /dev/shm is 64 MiB. */}}
- name: KUBESAGE_RING
  value: /tmp/kubesage-ring
- name: KUBESAGE_RING_MB
  value: {{ .Values.ui.ringSizeMb | quote }}
{{- /* No nodes/proxy access and maybe a read-only database: the local-cluster disk exporter stays off. */}}
- name: KUBESAGE_KUBESTATS
  value: "off"
- name: HOME
  value: /home/kubesage
{{- with .Values.extraEnv }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{- define "kubesage.headers" -}}
{{- $pairs := list }}
{{- range $k, $v := . }}{{ $pairs = append $pairs (printf "%s=%s" $k $v) }}{{ end }}
{{- join "," $pairs }}
{{- end }}

{{- define "kubesage.volumeMounts" -}}
- {name: config, mountPath: /etc/kubesage/config, readOnly: true}
- {name: tmp, mountPath: /tmp}
- {name: home, mountPath: /home/kubesage}
{{- if .Values.metrics.tls.secretName }}
- {name: prom-tls, mountPath: /etc/kubesage/prom-tls, readOnly: true}
{{- end }}
{{- with .Values.extraVolumeMounts }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{- define "kubesage.volumes" -}}
- name: config
  configMap: {name: {{ include "kubesage.fullname" . }}-config}
- name: tmp
  emptyDir: {}
- name: home
  emptyDir: {}
{{- if .Values.metrics.tls.secretName }}
- name: prom-tls
  secret: {secretName: {{ .Values.metrics.tls.secretName }}}
{{- end }}
{{- with .Values.extraVolumes }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{- define "kubesage.podExtras" -}}
{{- with .Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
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
{{- with .Values.priorityClassName }}
priorityClassName: {{ . }}
{{- end }}
{{- end }}
