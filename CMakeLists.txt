# Copyright (C) Krzysztof Jakubowski <nadult@fastmail.fm>
# This file is part of libfwk. See license.txt for details.

# TODO: paranoid mode
# TODO: look for more stuff worth restoring from makefiles

cmake_minimum_required(VERSION 3.23)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
if (CMAKE_GENERATOR MATCHES "Visual Studio")
	set(CMAKE_GENERATOR_TOOLSET "ClangCL")
endif()

# =================================================================================================
# region                                    Options
# =================================================================================================

option(FWK_BUILD_TESTS "Enable building of tests" ON)
option(FWK_BUILD_TOOLS "Enable building of tools" ON)
option(FWK_UNITY_BUILD "Enable unity builds for faster compilation" OFF)

option(FWK_GEOM "Enable geometry module" ON)
option(FWK_EXR "Enable loading & saving of EXR images (requires OpenEXR)" OFF)

set(FWK_DEPENDENCIES_DIR "${CMAKE_CURRENT_SOURCE_DIR}/dependencies" CACHE PATH
	"Directory containing libfwk dependencies")

if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/extern/imgui/imgui.h")
option(FWK_IMGUI "Enable ImGui support" ON)
else()
option(FWK_IMGUI "Enable ImGui support" OFF)
endif()

option(FWK_IMGUI_DEMO "Enable ImGui demo window in ImGui-based apps" OFF)

# Export to cache so other included files can see the choices
set(FWK_BUILD_TESTS ${FWK_BUILD_TESTS} CACHE BOOL "Enable building of tests" FORCE)
set(FWK_BUILD_TOOLS ${FWK_BUILD_TOOLS} CACHE BOOL "Enable building of tools" FORCE)

message(STATUS "FWK: Build tests = ${FWK_BUILD_TESTS}")
message(STATUS "FWK: Build tools = ${FWK_BUILD_TOOLS}")
message(STATUS "FWK: Unity build = ${FWK_UNITY_BUILD}")
message(STATUS "FWK: Enable geometry module = ${FWK_GEOM}")
message(STATUS "FWK: Enable EXR support = ${FWK_EXR}")
message(STATUS "FWK: Enable ImGui support = ${FWK_IMGUI}")
message(STATUS "FWK: Dependencies dir = ${FWK_DEPENDENCIES_DIR}")

# =================================================================================================
# region                   Compiler configuration & default compiler flags
# =================================================================================================

if(FWK_UNITY_BUILD AND NOT CMAKE_BUILD_TYPE STREQUAL "Clangd")
	set(CMAKE_UNITY_BUILD ON)
endif()


set(CMAKE_CONFIGURATION_TYPES "Debug;Release;Develop;Clangd" CACHE STRING "" FORCE)

# Configuration-specific compiler flags
if (WIN32)
	# MSVC flags
	set(CMAKE_CXX_FLAGS_DEBUG "/Zi /Od /MDd" CACHE STRING "" FORCE)
	set(CMAKE_CXX_FLAGS_DEVELOP "/Zi /O2 /MD" CACHE STRING "" FORCE)
	set(CMAKE_CXX_FLAGS_RELEASE "/O2 /Ob2 /MD" CACHE STRING "" FORCE)
	set(CMAKE_CXX_FLAGS_CLANGD "/Zi /Od /MDd" CACHE STRING "" FORCE)

	set(CMAKE_C_FLAGS_DEBUG ${CMAKE_CXX_FLAGS_DEBUG} CACHE STRING "" FORCE)
	set(CMAKE_C_FLAGS_DEVELOP ${CMAKE_CXX_FLAGS_DEVELOP} CACHE STRING "" FORCE)
	set(CMAKE_C_FLAGS_RELEASE ${CMAKE_CXX_FLAGS_RELEASE} CACHE STRING "" FORCE)
	set(CMAKE_C_FLAGS_CLANGD ${CMAKE_CXX_FLAGS_CLANGD} CACHE STRING "" FORCE)
else()
	# GCC/Clang flags
	set(CMAKE_CXX_FLAGS_DEBUG "-g -O0" CACHE STRING "" FORCE)
	set(CMAKE_CXX_FLAGS_DEVELOP "-g -O2" CACHE STRING "" FORCE)
	set(CMAKE_CXX_FLAGS_RELEASE "-O3" CACHE STRING "" FORCE)
	set(CMAKE_CXX_FLAGS_CLANGD "-g -O0" CACHE STRING "" FORCE)

	set(CMAKE_C_FLAGS_DEBUG ${CMAKE_CXX_FLAGS_DEBUG} CACHE STRING "" FORCE)
	set(CMAKE_C_FLAGS_DEVELOP ${CMAKE_CXX_FLAGS_DEVELOP} CACHE STRING "" FORCE)
	set(CMAKE_C_FLAGS_RELEASE ${CMAKE_CXX_FLAGS_RELEASE} CACHE STRING "" FORCE)
	set(CMAKE_C_FLAGS_CLANGD ${CMAKE_CXX_FLAGS_CLANGD} CACHE STRING "" FORCE)
endif()

add_compile_definitions(
	$<$<CONFIG:Debug,Clangd>:FWK_DEBUG>
	$<$<CONFIG:Develop>:FWK_DEVELOP>
	$<$<CONFIG:Release>:FWK_RELEASE>
	FWK_DWARF_DISABLED
)

# Set default build type if not specified
if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
	set(CMAKE_BUILD_TYPE "Develop" CACHE STRING "Choose the type of build." FORCE)
	set_property(CACHE CMAKE_BUILD_TYPE PROPERTY STRINGS "Debug" "Release" "Develop" "Clangd")
endif()


# =================================================================================================
# region 				             Utility functions & macros
# =================================================================================================

function(fwk_add_imported_dll TARGET_NAME DLL_NAME IMPLIB_NAME)
	add_library(${TARGET_NAME} SHARED IMPORTED)
	set_target_properties(${TARGET_NAME} PROPERTIES
		IMPORTED_LOCATION "${FWK_DEPENDENCIES_DIR}/bin/${DLL_NAME}"
		IMPORTED_IMPLIB "${FWK_DEPENDENCIES_DIR}/lib/${IMPLIB_NAME}")
endfunction()

function(copy_runtime_dlls target)
	if(WIN32)
		set(dlls "$<TARGET_RUNTIME_DLLS:${target}>")
		set(copy_cmd "$<IF:$<BOOL:${dlls}>,copy_if_different,true>")
		add_custom_command(TARGET ${target} POST_BUILD
			COMMAND ${CMAKE_COMMAND} -E ${copy_cmd} ${dlls} "$<TARGET_FILE_DIR:${target}>"
			COMMAND_EXPAND_LISTS)
	endif()
endfunction()

function(fwk_add_program GROUP NAME)
	set(_SOURCES "${GROUP}/${NAME}.cpp")
	list(TRANSFORM _SOURCES PREPEND "src/")

	set(TARGET_NAME "${GROUP}_${NAME}")
	add_executable(${TARGET_NAME} ${_SOURCES})
	target_link_libraries(${TARGET_NAME} PRIVATE libfwk)
	set_target_properties(${TARGET_NAME} PROPERTIES
		RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/$<CONFIG>/${GROUP}")
	set_target_properties(${TARGET_NAME} PROPERTIES RUNTIME_OUTPUT_NAME "${NAME}")
	copy_runtime_dlls(${TARGET_NAME})
endfunction()

macro(append_files LIST_NAME PREFIX EXTENSION)
	foreach(_NAME ${ARGN})
		if("${PREFIX}" STREQUAL "./")
			list(APPEND ${LIST_NAME} "${_NAME}${EXTENSION}")
		else()
			list(APPEND ${LIST_NAME} "${PREFIX}${_NAME}${EXTENSION}")
		endif()
	endforeach()
endmacro()

macro(add_headers MODULE_NAME PREFIX)
	append_files(HEADERS_${MODULE_NAME} ${PREFIX} .h ${ARGN})
endmacro()

macro(add_sources MODULE_NAME PREFIX)
	append_files(SOURCES_${MODULE_NAME} ${PREFIX} .cpp ${ARGN})
endmacro()

macro(add_headers_and_sources MODULE_NAME PREFIX)
	add_headers(${MODULE_NAME} ${PREFIX} ${ARGN})
	add_sources(${MODULE_NAME} ${PREFIX} ${ARGN})
endmacro()

function(fwk_add_module TARGET_NAME MODULE_NAME)
	set(_SOURCES ${SOURCES_${MODULE_NAME}})
	list(TRANSFORM _SOURCES PREPEND "src/")
	set(_HEADERS ${HEADERS_${MODULE_NAME}})
	list(TRANSFORM _HEADERS PREPEND "include/fwk/")

	string(REGEX REPLACE "^fwk_([^_]*).*" "\\1" GROUP_NAME ${MODULE_NAME})
	source_group("${GROUP_NAME}" FILES ${_SOURCES})
	source_group("${GROUP_NAME}" FILES ${_HEADERS})
	target_sources(${TARGET_NAME} PRIVATE ${_SOURCES})
	target_sources(${TARGET_NAME} PUBLIC FILE_SET HEADERS BASE_DIRS include FILES ${_HEADERS})
	set_source_files_properties(${_SOURCES} PROPERTIES UNITY_GROUP "${MODULE_NAME}")
endfunction()


# =================================================================================================
# region 				              libfwk project definition
# =================================================================================================

project(libfwk)

add_headers_and_sources(fwk_base ./
	any any_config base_vector bit_vector enum format hash_map_stats logger parse slab_allocator str
	type_info)
add_headers(fwk_base ./
	algorithm array dynamic enum_flags enum_map fwd_member hash_map hash_map_storage hash_set heap
	index_range light_tuple list_node maybe maybe_ref meta_base meta/iterator meta/operator
	meta/range pod_vector span sparse_span sparse_vector static_vector tag_id type_info_gen variant
	vector vector_map)

add_headers_and_sources(fwk_sys io/
	file_stream file_system zstd_stream memory_stream package_file stream url_fetch xml)
add_headers_and_sources(fwk_sys sys/
	assert assert_impl backtrace error exception expected input memory on_fail thread)
add_headers_and_sources(fwk_sys ./ sys_base)
add_headers(fwk_sys sys/ platform)

add_headers_and_sources(fwk_math math/
	affine_trans box cylinder frustum gcd line matrix3 matrix4 obox plane projection qint quat
	random rational rational_angle ray rotation segment tetrahedron triangle)
add_headers(fwk_math math/
	axis_angle box_iter constants direction dual hash interpolation interval isect_param sat_test)
add_headers(fwk_math ./ math_base)
add_sources(fwk_math math/ base matrix4_transform)

add_headers_and_sources(fwk_gfx gfx/
	camera camera_control canvas_2d canvas_3d color colored_quad colored_triangle drawing
	dynamic_mesh fpp_camera image investigate investigator2 investigator3 matrix_stack
	orbiting_camera ortho_camera plane_camera shader_compiler shader_debug shader_defs
	shader_reflection)
add_headers(fwk_gfx gfx/ camera_variant image_view)
add_sources(fwk_gfx gfx/ image_ktx2 image_tga)
if(FWK_EXR)
	add_sources(fwk_gfx gfx/ image_exr)
endif()

add_headers_and_sources(fwk_gfx_font gfx/ font font_factory font_finder)
add_headers_and_sources(fwk_gfx_mesh gfx/
	animated_model converter mesh mesh_buffers mesh_indices model model_anim model_node pose)
add_sources(fwk_gfx_mesh gfx/ mesh_constructor)
add_sources(fwk_gfx_stbi gfx/ image_stbi image_stbir)

add_headers_and_sources(fwk_vulkan vulkan/
	vulkan_internal # It has to be first for unity builds: it includes volk.c
	vulkan_buffer vulkan_command_queue vulkan_descriptor_manager vulkan_device vulkan_framebuffer
	vulkan_image vulkan_instance vulkan_memory_manager vulkan_pipeline vulkan_ray_tracing
	vulkan_render_pass vulkan_shader vulkan_storage vulkan_swap_chain vulkan_window)
add_headers_and_sources(fwk_vulkan ./ vulkan_base)
add_headers(fwk_vulkan vulkan/ vulkan_buffer_span vulkan_type_list)

add_headers_and_sources(fwk_audio audio/ al_device ogg_stream sound)
add_headers(fwk_audio ./ audio_base)

# Note: perf/analyzer.cpp is in gui module
add_headers_and_sources(fwk_perf perf/ exec_tree manager thread_context)
add_headers(fwk_perf perf/ analyzer)
add_headers(fwk_perf ./ perf_base)
add_sources(fwk_perf perf/ perf_base)

add_headers_and_sources(fwk_geom geom/ contour procgen regular_grid segment_grid)
add_headers(fwk_geom geom/ contour_funcs)
add_sources(fwk_geom ./ geom_base)
add_headers_and_sources(fwk_geom_graph geom/ element_ref geom_graph graph)
add_headers_and_sources(fwk_geom_voronoi geom/ delaunay voronoi wide_int)
add_sources(fwk_geom_voronoi geom/ voronoi_constructor)

add_sources(fwk_gui_imgui1 ../extern/imgui/ imgui)
add_sources(fwk_gui_imgui2 ../extern/imgui/ imgui_draw misc/freetype/imgui_freetype)
add_sources(fwk_gui_imgui3 ../extern/imgui/ imgui_widgets imgui_tables)
add_sources(fwk_gui_imgui_demo ../extern/imgui/ imgui_demo)
add_sources(fwk_gui gui/ gui popups widgets)
add_sources(fwk_gui perf/ analyzer)

set(FWK_MODULES fwk_base fwk_sys fwk_math fwk_gfx fwk_gfx_font fwk_gfx_mesh fwk_vulkan fwk_gfx_stbi
	fwk_audio fwk_perf)

if(FWK_GEOM)
	list(APPEND FWK_MODULES fwk_geom fwk_geom_graph fwk_geom_voronoi)
endif()

if(FWK_IMGUI)
	list(APPEND FWK_MODULES fwk_gui_imgui1 fwk_gui_imgui2 fwk_gui_imgui3 fwk_gui)
	set_source_files_properties(src/../extern/imgui/imgui_draw.cpp
								PROPERTIES COMPILE_DEFINITIONS IMGUI_ENABLE_FREETYPE)
	if(FWK_IMGUI_DEMO)
		list(APPEND FWK_MODULES fwk_gui_imgui_demo)
	endif()
endif()

add_library(libfwk STATIC)
foreach(MODULE ${FWK_MODULES})
	fwk_add_module(libfwk ${MODULE})
endforeach()

if(FWK_BUILD_TESTS)
	if(FWK_GEOM)
		fwk_add_program(tests geom)
	endif()
	fwk_add_program(tests hash_map_perf)
	fwk_add_program(tests math)
	fwk_add_program(tests models)
	fwk_add_program(tests stuff)
	fwk_add_program(tests variant_perf)
	fwk_add_program(tests vector_perf)
	fwk_add_program(tests window)
endif()

if(FWK_BUILD_TOOLS)
	fwk_add_program(tools model_convert)
	fwk_add_program(tools model_viewer)
endif()

include_directories(src/ extern/imgui/)

target_include_directories(libfwk
  PUBLIC  ${CMAKE_CURRENT_SOURCE_DIR}/include
  PUBLIC  ${FWK_DEPENDENCIES_DIR}/include
  PUBLIC  ${FWK_DEPENDENCIES_DIR}/include/freetype2
  PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)

target_link_directories(libfwk
  PUBLIC ${FWK_DEPENDENCIES_DIR}/lib)


if(WIN32)
	fwk_add_imported_dll(shaderc-shared shaderc_shared.dll shaderc-shared.lib)
	fwk_add_imported_dll(zstd-shared zstd.dll zstd-shared.lib)
	target_link_libraries(libfwk
		SDL3 dbghelp winmm version setupapi dwrite Imm32 freetype zlib
		$<IF:$<CONFIG:Release>,shaderc-combined,shaderc-shared>
		$<IF:$<CONFIG:Release>,zstd,zstd-shared>)
else()
	target_link_libraries(libfwk SDL3 shaderc-combined freetype z zstd)
	set_target_properties(libfwk PROPERTIES  OUTPUT_NAME "fwk")
endif()

if(FWK_EXR)
	target_compile_definitions(libfwk PUBLIC FWK_EXR_ENABLED)
	target_include_directories(libfwk PRIVATE ${FWK_DEPENDENCIES_DIR}/include/OpenEXR)
	if(WIN32)
		fwk_add_imported_dll(OpenEXRCore-shared OpenEXRCore.dll OpenEXRCore-shared.lib)

		target_link_libraries(libfwk
			$<IF:$<CONFIG:Release>,OpenEXRCore,OpenEXRCore-shared> deflate)
	else()
		target_link_libraries(libfwk OpenEXRCore deflate)
	endif()
endif()

if (CMAKE_GENERATOR MATCHES "Visual Studio")
	target_sources(libfwk PRIVATE libfwk.natstepfilter)
	target_sources(libfwk PRIVATE libfwk.natvis)
endif()

if(FWK_UNITY_BUILD)
	set_target_properties(libfwk PROPERTIES UNITY_BUILD ON)
	set_target_properties(libfwk PROPERTIES UNITY_BUILD_MODE GROUP)
endif()

# This is required for clang __int128 support on Windows
if (WIN32)
    string(REGEX REPLACE "^([0-9]+)\\..*" "\\1" CLANG_MAJOR_VERSION ${CMAKE_CXX_COMPILER_VERSION})
	get_filename_component(CLANG_MAIN_DIR_PATH "${CMAKE_CXX_COMPILER}/../.." ABSOLUTE)
	set(CLANG_RT_LIB_PATH "${CLANG_MAIN_DIR_PATH}/lib/clang/${CLANG_MAJOR_VERSION}/lib/windows/")
	target_link_libraries(libfwk ${CLANG_RT_LIB_PATH}/clang_rt.builtins-x86_64.lib)
endif()

if ((CMAKE_GENERATOR MATCHES "Visual Studio") AND NOT (CMAKE_CXX_COMPILER_ID MATCHES "Clang"))
	message(FATAL_ERROR "Visual Studio builds require ClangCL toolset.\n"
			"You can enable it with: set(CMAKE_GENERATOR_TOOLSET \"ClangCL\")")
endif()
