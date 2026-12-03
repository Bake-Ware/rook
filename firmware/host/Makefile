# The host build of the Rook remote's firmware (host_main.cpp): rookcore and the remote app as
# the ESP32-S3 runs them, for a PC. `make` builds ./build/rook-remote-host. g++ and gcc only.
BUILD ?= build
CXXFLAGS ?= -std=c++17 -O1 -g -Wall -Wno-unused-function -pthread
CFLAGS ?= -O2 -g
INC = -I../rookcore/src -I../remoteapp/src
SRC = ../rookcore/src/rc_crypto.cpp ../rookcore/src/rc_tele.cpp ../rookcore/src/rc_net.cpp \
      ../rookcore/src/rc_worker.cpp ../remoteapp/src/remote_app.cpp host_main.cpp
CSRC = ../rookcore/third_party/monocypher/monocypher.c ../rookcore/third_party/monocypher/monocypher-ed25519.c
OBJ = $(patsubst %.cpp,$(BUILD)/%.o,$(notdir $(SRC))) $(patsubst %.c,$(BUILD)/%.o,$(notdir $(CSRC)))
VPATH = ../rookcore/src ../remoteapp/src ../rookcore/third_party/monocypher .

$(BUILD)/rook-remote-host: $(OBJ)
	$(CXX) $(CXXFLAGS) -o $@ $^

$(BUILD)/vectors: $(BUILD)/vectors.o $(BUILD)/rc_crypto.o $(BUILD)/rc_worker.o $(BUILD)/rc_net.o $(BUILD)/rc_tele.o \
                  $(BUILD)/monocypher.o $(BUILD)/monocypher-ed25519.o
	$(CXX) $(CXXFLAGS) -o $@ $^

$(BUILD)/%.o: %.cpp | $(BUILD)
	$(CXX) $(CXXFLAGS) $(INC) -c -o $@ $<

$(BUILD)/%.o: %.c | $(BUILD)
	$(CC) $(CFLAGS) -c -o $@ $<

$(BUILD):
	mkdir -p $(BUILD)

clean:
	rm -rf $(BUILD)

.PHONY: clean
