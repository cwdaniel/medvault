# Keycloak for MedVault: the login, with sign-in pages that look like MedVault.
FROM quay.io/keycloak/keycloak:26.8.4
COPY theme/medvault /opt/keycloak/themes/medvault
COPY medvault-realm.json /opt/keycloak/data/import/medvault-realm.json
RUN /opt/keycloak/bin/kc.sh build --db=postgres --http-relative-path=/auth
