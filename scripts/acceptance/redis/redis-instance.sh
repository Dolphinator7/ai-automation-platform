#!/usr/bin/env bash
set -euo pipefail

action="${1:-}"
instance_dir="${2:-}"
run_id="${3:-}"

if [[ ! "$run_id" =~ ^[0-9a-f]{32}$ ]]; then
    echo "harness_instance=FAIL"
    exit 2
fi

expected_dir="/tmp/atlasops-rate-acceptance-${run_id}"
if [[ "$instance_dir" != "$expected_dir" ]]; then
    echo "harness_instance=FAIL"
    exit 2
fi

check_marker() {
    [[ -f "$instance_dir/.atlasops-acceptance" ]] &&
        [[ "$(cat "$instance_dir/.atlasops-acceptance")" == "$run_id" ]]
}

check_owned_process() {
    local pid args comm
    [[ -f "$instance_dir/redis.pid" ]] || return 1
    pid="$(cat "$instance_dir/redis.pid")"
    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    kill -0 "$pid" 2>/dev/null || return 1
    comm="$(cat "/proc/${pid}/comm" 2>/dev/null || true)"
    [[ "$comm" == "redis-server" ]] || return 1
    [[ "$(readlink "/proc/${pid}/cwd" 2>/dev/null || true)" == "$instance_dir" ]] || return 1
    args="$(tr '\0' ' ' < "/proc/${pid}/cmdline" 2>/dev/null || true)"
    [[ "$args" == *"127.0.0.1:16379"* ]] || return 1
    printf '%s' "$pid"
}

verify_listener() {
    local listeners
    listeners="$(ss -H -ltn sport = :16379)"
    [[ "$listeners" == *"127.0.0.1:16379"* ]] || return 1
    [[ "$listeners" != *"0.0.0.0:16379"* ]] || return 1
    [[ "$listeners" != *"[::]:16379"* ]] || return 1
}

start_instance() {
    local ca_pid
    if [[ -e "$instance_dir" ]] || [[ -n "$(ss -H -ltn sport = :16379)" ]]; then
        echo "redis_start=FAIL"
        return 2
    fi

    mkdir -m 700 "$instance_dir"
    printf '%s' "$run_id" > "$instance_dir/.atlasops-acceptance"
    chmod 600 "$instance_dir/.atlasops-acceptance"
    umask 077

    cat > "$instance_dir/ca.cnf" <<'EOF'
[ req ]
prompt = no
distinguished_name = subject
x509_extensions = ca_extensions

[ subject ]
CN = AtlasOps Disposable Acceptance CA

[ ca_extensions ]
basicConstraints = critical,CA:TRUE
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
EOF

    cat > "$instance_dir/untrusted-ca.cnf" <<'EOF'
[ req ]
prompt = no
distinguished_name = subject
x509_extensions = ca_extensions

[ subject ]
CN = AtlasOps Untrusted Acceptance CA

[ ca_extensions ]
basicConstraints = critical,CA:TRUE
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
EOF

    cat > "$instance_dir/server.cnf" <<'EOF'
[ req ]
prompt = no
distinguished_name = subject

[ subject ]
CN = localhost

[ server_extensions ]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:localhost
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid,issuer
EOF

    if ! {
        openssl req -x509 -newkey rsa:2048 -nodes \
            -keyout "$instance_dir/ca.key" \
            -out "$instance_dir/ca.crt" \
            -days 2 -sha256 -config "$instance_dir/ca.cnf"
        openssl req -x509 -newkey rsa:2048 -nodes \
            -keyout "$instance_dir/untrusted-ca.key" \
            -out "$instance_dir/untrusted-ca.crt" \
            -days 2 -sha256 -config "$instance_dir/untrusted-ca.cnf"
        openssl req -new -newkey rsa:2048 -nodes \
            -keyout "$instance_dir/server.key" \
            -out "$instance_dir/server.csr" \
            -config "$instance_dir/server.cnf"
        openssl x509 -req \
            -in "$instance_dir/server.csr" \
            -CA "$instance_dir/ca.crt" \
            -CAkey "$instance_dir/ca.key" \
            -CAcreateserial \
            -out "$instance_dir/server.crt" \
            -days 2 -sha256 \
            -extfile "$instance_dir/server.cnf" \
            -extensions server_extensions
        openssl verify -CAfile "$instance_dir/ca.crt" \
            -verify_hostname localhost "$instance_dir/server.crt"
    } > "$instance_dir/certificate-generation.log" 2>&1; then
        echo "certificate_setup=FAIL"
        return 12
    fi
    chmod 600 "$instance_dir/ca.key" "$instance_dir/untrusted-ca.key" "$instance_dir/server.key"

    cat > "$instance_dir/redis.conf" <<EOF
bind 127.0.0.1
protected-mode yes
port 0
tls-port 16379
tls-cert-file $instance_dir/server.crt
tls-key-file $instance_dir/server.key
tls-ca-cert-file $instance_dir/ca.crt
tls-auth-clients no
tls-protocols "TLSv1.2 TLSv1.3"
daemonize yes
supervised no
pidfile $instance_dir/redis.pid
logfile $instance_dir/redis.log
dir $instance_dir
dbfilename acceptance.rdb
appendonly no
save ""
loglevel warning
databases 1
EOF
    chmod 600 "$instance_dir/redis.conf"

    redis-server "$instance_dir/redis.conf" >/dev/null 2>&1
    for _ in $(seq 1 100); do
        if [[ -f "$instance_dir/redis.pid" ]]; then
            ca_pid="$(check_owned_process)" || ca_pid=""
            if [[ -n "$ca_pid" ]] && verify_listener; then
                if redis-cli --tls --cacert "$instance_dir/ca.crt" \
                    -h localhost -p 16379 ping 2>/dev/null | grep -qx PONG; then
                    echo "redis_start=PASS"
                    return 0
                fi
            fi
        fi
        sleep 0.1
    done

    echo "redis_start=FAIL"
    return 3
}

stop_instance() {
    local pid
    if [[ ! -e "$instance_dir" ]]; then
        echo "redis_cleanup=NO_INSTANCE"
        return 0
    fi
    if ! check_marker; then
        echo "redis_cleanup=REFUSED_UNOWNED_DIRECTORY"
        return 4
    fi

    if pid="$(check_owned_process)"; then
        kill -CONT "$pid" 2>/dev/null || true
        kill -TERM "$pid"
        for _ in $(seq 1 100); do
            if ! kill -0 "$pid" 2>/dev/null; then
                break
            fi
            sleep 0.1
        done
        if kill -0 "$pid" 2>/dev/null; then
            echo "redis_cleanup=REFUSED_PROCESS_DID_NOT_STOP"
            return 5
        fi
    elif [[ -f "$instance_dir/redis.pid" ]]; then
        pid="$(cat "$instance_dir/redis.pid")"
        if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
            echo "redis_cleanup=REFUSED_UNVERIFIED_PROCESS"
            return 6
        fi
    fi

    rm -rf -- "$instance_dir"
    echo "redis_cleanup=PASS"
}

case "$action" in
    start)
        start_instance
        ;;
    status)
        if check_marker && check_owned_process >/dev/null && verify_listener; then
            echo "redis_instance_isolated=PASS"
        else
            echo "redis_instance_isolated=FAIL"
            exit 7
        fi
        ;;
    pause)
        if ! check_marker || ! pid="$(check_owned_process)"; then
            echo "redis_pause=REFUSED_UNOWNED_PROCESS"
            exit 8
        fi
        kill -STOP "$pid"
        for _ in $(seq 1 50); do
            if [[ "$(ps -o stat= -p "$pid" 2>/dev/null || true)" == *T* ]]; then
                echo "redis_pause=PASS"
                exit 0
            fi
            sleep 0.1
        done
        echo "redis_pause=FAIL"
        exit 9
        ;;
    resume)
        if ! check_marker || ! pid="$(check_owned_process)"; then
            echo "redis_resume=REFUSED_UNOWNED_PROCESS"
            exit 10
        fi
        kill -CONT "$pid"
        for _ in $(seq 1 100); do
            if redis-cli --tls --cacert "$instance_dir/ca.crt" \
                -h localhost -p 16379 ping 2>/dev/null | grep -qx PONG; then
                echo "redis_resume=PASS"
                exit 0
            fi
            sleep 0.1
        done
        echo "redis_resume=FAIL"
        exit 11
        ;;
    stop)
        stop_instance
        ;;
    *)
        echo "harness_action=INVALID"
        exit 64
        ;;
esac
