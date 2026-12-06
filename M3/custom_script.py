Import("env")

print("env[PIOENV] =", env["PIOENV"])
print("env[PROJECT_SRC_DIR] =", env["PROJECT_SRC_DIR"])
print("env[PROJECT_DATA_DIR] =", env["PROJECT_DATA_DIR"])
print("env.subst('data_dir_$PIOENV')", env.subst('data_dir_$PIOENV'))

env.Replace(PROJECT_DATA_DIR = env.subst("data_dir_$PIOENV"))
print("env[PROJECT_DATA_DIR] =", env["PROJECT_DATA_DIR"])


env.Replace(PROJECT_SRC_DIR = env["PROJECT_DIR"] + "\disp\src")
print("env[PROJECT_SRC_DIR] =", env["PROJECT_SRC_DIR"])

#if env["PIOENV"] == "cube-m3-disp":
#    env.Replace(PROJECT_SRC_DIR=env.subst("data_dir_$PIOENV"))
#elif env["PIOENV"] == "cube-m3-base":
#    env.Replace(PROJECT_SRC_DIR=env.subst("data_dir_$PIOENV"))
