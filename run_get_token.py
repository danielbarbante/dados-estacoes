import os, sys
from main import load_env_file, obtain_token, ENV_FILE

load_env_file(ENV_FILE)
try:
    token = obtain_token(os.getenv('EMAIL'), os.getenv('PASSWORD'))
    print('TOKEN_SAVED')
    sys.exit(0)
except Exception as e:
    print('ERROR:' + str(e))
    sys.exit(1)
