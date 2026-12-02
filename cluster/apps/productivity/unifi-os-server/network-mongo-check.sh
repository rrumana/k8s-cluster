#!/bin/sh
case "$1" in systemctl|/bin/systemctl|/usr/bin/systemctl)
    if [ "$#" -eq 3 ] && [ "$2" = start ] && { [ "$3" = mongodb ] || [ "$3" = mongodb.service ]; }; then
        exec /bin/systemctl is-active --quiet mongodb.service
    fi ;;
esac
exec /usr/bin/sudo "$@"
