FROM postgres:17.9-alpine AS build
ADD https://codeload.github.com/pgvector/pgvector/tar.gz/f37c13f68b57d2c3472b2214fbcff699d6d34876 /tmp/pgvector.tar.gz
RUN apk add --no-cache build-base clang llvm && \
    mkdir /tmp/pgvector && \
    tar -xf /tmp/pgvector.tar.gz -C /tmp/pgvector --strip-components=1 && \
    make -C /tmp/pgvector OPTFLAGS="" with_llvm=no && \
    make -C /tmp/pgvector with_llvm=no install

FROM postgres:17.9-alpine
COPY --from=build /usr/local/lib/postgresql/vector.so /usr/local/lib/postgresql/
COPY --from=build /usr/local/share/postgresql/extension/vector* /usr/local/share/postgresql/extension/
