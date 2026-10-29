#include <iostream>

int main() {
#if defined(__aarch64__)
    constexpr const char* architecture = "arm64";
#elif defined(__arm__)
    constexpr const char* architecture = "arm32";
#else
    constexpr const char* architecture = "other";
#endif

    std::cout << "PocketFleet Android C++ compile succeeded on " << architecture << '\n';
    return 0;
}
