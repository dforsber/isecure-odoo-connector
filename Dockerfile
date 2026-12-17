FROM public.ecr.aws/docker/library/odoo:19.0@sha256:bbd1adfd309c51fe0f37bb5393cd7af7daf4b0618abffefea7809659a33d73a0
USER root
COPY requirements.txt /tmp/isecure-requirements.txt
RUN pip install --no-cache-dir --break-system-packages \
    -r /tmp/isecure-requirements.txt \
    'PGPy==0.6.0' && python3 -c 'from isecure_client import ISECureClient, ProcessingClient'
RUN set -eu; mkdir -p /opt/oca; \
    curl -fsSL https://codeload.github.com/OCA/account-reconcile/tar.gz/3878aff3c54b6a8777dcb9cd0d1b6f77e3d1283d -o /tmp/base.tar.gz; \
    echo 'eaabf5f7614cdd7a51f45cb68165b5aad6532478bbc78f4cc3f17e835139ccc8  /tmp/base.tar.gz' | sha256sum -c -; \
    tar -xzf /tmp/base.tar.gz --wildcards --strip-components=1 -C /opt/oca '*/account_statement_base/*' '*/account_reconcile_oca/*'; \
    curl -fsSL https://codeload.github.com/OCA/bank-statement-import/tar.gz/5f723d23d3364b0fae037e786435a832381f271e -o /tmp/import.tar.gz; \
    echo '873d5e02f0d30379604c23f93552e76dba261289c85d658c64b94e5fc5ce419a  /tmp/import.tar.gz' | sha256sum -c -; \
    tar -xzf /tmp/import.tar.gz --wildcards --strip-components=1 -C /opt/oca '*/account_statement_import_base/*' '*/account_statement_import_file/*' '*/account_statement_import_camt/*'; \
    rm /tmp/base.tar.gz /tmp/import.tar.gz
RUN set -eu; python3 -c 'import unidecode'; \
    curl -fsSL https://codeload.github.com/OCA/bank-payment/tar.gz/f289d7f6be1a94a607d1277b3b22fb549d14612d -o /tmp/payment.tar.gz; \
    echo '2f75abd9deda914b19cef1eda70e8bc02952b2c40ef8d6b95039799a5bd0cb93  /tmp/payment.tar.gz' | sha256sum -c -; \
    tar -xzf /tmp/payment.tar.gz --wildcards --strip-components=1 -C /opt/oca \
        '*/account_payment_mode/*' '*/account_payment_order/*' \
        '*/account_banking_pain_base/*' '*/account_banking_sepa_credit_transfer/*'; \
    rm /tmp/payment.tar.gz
USER odoo
