#!/bin/sh
# This image's device ID helper reads public device metadata as the caller.
if [ "$#" -eq 2 ] && [ "$2" = id ]; then
    case "$1" in
        ubnt-tools|/sbin/ubnt-tools|/usr/sbin/ubnt-tools)
            exec /sbin/ubnt-tools id
            ;;
    esac
fi
exec /usr/bin/sudo "$@"
