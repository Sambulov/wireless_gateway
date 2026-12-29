#pragma once
/* Типы берём системные, а адрес клиента отвечает поддельная сеть: настоящих
 * сокетов в тестах нет. */

#include <netinet/in.h>
#include <sys/socket.h>

int net_stub_getpeername(int fd, struct sockaddr *addr, socklen_t *len);

#define getpeername net_stub_getpeername
