# Build and run the firmware's unit tests on a normal computer:
#   make -C firmware/pico_interceptor/test
SRC = ../src/lin_frame.c ../src/host_proto.c ../src/climate_map.c ../src/power_logic.c ../src/trailer.c ../src/swc.c

test: test_main.c $(SRC)
	$(CC) -Wall -Wextra -std=c11 -o test_runner test_main.c $(SRC)
	./test_runner

clean:
	rm -f test_runner
