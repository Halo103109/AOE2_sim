start_random
  percent_chance 50 #define LARGE_GROVES
  percent_chance 50 #define SMALL_GROVES
end_random
if LARGE_GROVES
  #const WOODS rnd(10,14)
elseif SMALL_GROVES
  #const WOODS rnd(20,24)
else
  #const WOODS 16
endif
