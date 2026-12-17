#!/bin/sh
set -eu
umask 077

# Restrict template values so XML and sed replacement syntax cannot be injected.
for secret in "${SIP_PASSWORD:?}" "${FS_API_PASSWORD:?}"; do
    case "$secret" in
        *[!0-9a-f]*) echo "Passwords must be hexadecimal" >&2; exit 1 ;;
    esac
    [ "${#secret}" -ge 32 ] && [ "${#secret}" -le 128 ] || {
        echo "Passwords must contain 32-128 hexadecimal characters" >&2
        exit 1
    }
done
printf '%s\n' "${LAB_RTP_IP:?}" | awk -F. '
    NF != 4 { exit 1 }
    { for (i = 1; i <= NF; i++) if ($i !~ /^[0-9]+$/ || $i > 255) exit 1 }
' || { echo "LAB_RTP_IP must be an IPv4 address" >&2; exit 1; }

mkdir -p /tmp/lab-conf /tmp/lab-certs /tmp/lab-db /tmp/lab-log
sed -e "s/@SIP_PASSWORD@/$SIP_PASSWORD/g" \
    -e "s/@FS_API_PASSWORD@/$FS_API_PASSWORD/g" \
    -e "s/@LAB_RTP_IP@/$LAB_RTP_IP/g" \
    /lab/freeswitch.xml.template > /tmp/lab-conf/freeswitch.xml

exec /usr/bin/freeswitch -nf -nonat \
    -conf /tmp/lab-conf -certs /tmp/lab-certs \
    -db /tmp/lab-db -log /tmp/lab-log
