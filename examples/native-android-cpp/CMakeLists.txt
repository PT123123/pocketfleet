cmake_minimum_required(VERSION 3.20)
project(pocketfleet_android_cpp_smoke LANGUAGES CXX)

add_executable(pocketfleet-android-cpp-smoke src/main.cpp)
target_compile_features(pocketfleet-android-cpp-smoke PRIVATE cxx_std_17)
