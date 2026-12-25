# Транспорт WebSocket отдельно от шлюза: настоящие ws_transport.c, ws_out.c и
# ws_msg.c, под ними поддельная сеть (stubs/net_stub.c), над ними эхо из теста.
# Исходников api/ здесь нет намеренно: понадобились — значит, граница нарушена.
ROOT     := ../..
CPPUTEST := $(ROOT)/tests/cpputest/build_host/install
BUILD    := build
CONNS    := 10

INCLUDES := \
    -Istubs \
    -I$(ROOT)/transport/include \
    -I$(ROOT)/platform/include \
    -I$(ROOT)/CodeLibrary/CL \
    -I$(ROOT)/main \
    -I$(CPPUTEST)/include

# По умолчанию те же значения, что в sdkconfig прошивки.
CONFIG := \
    -DCONFIG_WS_TRANSPORT_MAX_CONNS=$(CONNS) \
    -DCONFIG_WEB_SOCKET_MAX_CLIENTS=10 \
    -DCONFIG_HTTPD_WS_POST_HANDSHAKE_CB_SUPPORT=1

SANITIZE := -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer

FLAGS    := -Wall -Wextra -g $(SANITIZE) $(CONFIG) $(INCLUDES)
LDFLAGS  := -L$(CPPUTEST)/lib -lCppUTest -lCppUTestExt $(SANITIZE)

VPATH := \
    $(ROOT)/main \
    $(ROOT)/CodeLibrary/CL/DataStructures/Src \
    $(ROOT)/CodeLibrary/CL/Workflow/Src \
    stubs

C_SRCS   := ws_transport.c ws_out.c ws_msg.c Event.c LinkedList.c Mem.c net_stub.c
CPP_SRCS := AllTests.cpp WsTransportTest.cpp

OBJS   := $(C_SRCS:%.c=$(BUILD)/%.o) $(CPP_SRCS:%.cpp=$(BUILD)/%.o)
TARGET := $(BUILD)/transport_tests

.PHONY: all run run_few_conns clean

all: $(TARGET)

run: $(TARGET)
	$< -v

# Соединений у транспорта меньше, чем WS-сокетов у порта: Kconfig это разрешает.
run_few_conns:
	$(MAKE) run CONNS=4 BUILD=$(BUILD)/conns4

# Нехватку памяти под сообщение устраивает тест (net_fail_alloc).
$(BUILD)/ws_transport.o $(BUILD)/ws_msg.o: FLAGS += -Dmalloc=net_malloc -Drealloc=net_realloc

$(OBJS): Makefile

$(TARGET): $(OBJS)
	g++ $^ $(LDFLAGS) -o $@

$(BUILD)/%.o: %.c | $(BUILD)
	gcc $(FLAGS) -MMD -MP -c $< -o $@

$(BUILD)/%.o: %.cpp | $(BUILD)
	g++ $(FLAGS) -MMD -MP -c $< -o $@

-include $(OBJS:.o=.d)

$(BUILD):
	mkdir -p $@

clean:
	rm -rf $(BUILD)
