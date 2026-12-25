# The stack's database: PostgreSQL 19 with PostGIS 3.7, plus the local TIGER geocoder.
#
# PostGIS 3.7 moved postgis_tiger_geocoder and address_standardizer out into projects of
# their own; the PostgreSQL apt repository (already set up in this image) packages both.
# The geocoder is pinned to 2025.2: its next release changes its tables' layout (marked a
# breaking change upstream), so moving past it is a deliberate step after testing.
#
# PostgreSQL 18 and its PostGIS libraries are here only for the one-time move of a stack's
# PostgreSQL 18 data (sss-db-entrypoint.sh runs pg_upgrade, which needs both versions'
# programs side by side).
#
# Built and pushed by CI (job db-image) as $CI_REGISTRY_IMAGE/db:19-3.7-<content hash>; the
# compose files name that tag (tests/test_db_image.py keeps them in step with this folder).
FROM postgis/postgis:19-3.7

# Databases made under PostGIS 3.6 load the standardizer as address_standardizer-3; the
# package names it address_standardizer. pg_upgrade needs the old name to exist, and the
# extension update afterwards points the functions at the new one (hence the link).
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        "postgresql-19-postgis-tiger-geocoder=2025.2-*" \
        postgresql-19-address-standardizer \
        postgresql-18 \
        postgresql-18-postgis-3 \
        postgresql-18-address-standardizer; \
    rm -rf /var/lib/apt/lists/*; \
    ln -s address_standardizer.so /usr/lib/postgresql/19/lib/address_standardizer-3.so

COPY sss-db-entrypoint.sh /usr/local/bin/sss-db-entrypoint.sh
RUN chmod 755 /usr/local/bin/sss-db-entrypoint.sh

ENTRYPOINT ["sss-db-entrypoint.sh"]
CMD ["postgres"]
