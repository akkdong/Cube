// HostCommand.cpp
//

#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <strings.h>
#include "HostCommand.h"
#include "logger.h"


///////////////////////////////////////////////////////////////////////////
// class HostCommand

HostCommand::HostCommand()
{
    reset();
}

void HostCommand::reset()
{
    memset(mBuffer, 0, sizeof(mBuffer));
    mPos = 0;
}

int HostCommand::push(int ch)
{
    int cmd = CMD_UNKNOWN;

    if (ch == '\r' || ch == '\n')
    {
        if (mPos > 0)
        {
            LOGv(">> %s", mBuffer);
            if (strncasecmp(mBuffer, "MUTE ", 5) == 0)
            {
                cmd = CMD_MUTE;

                mLastCommand.cmd = CMD_MUTE;
                mLastCommand.mute.state = parseBoolean(&mBuffer[5]) ? 1 : 0;
            }
            else if (strncasecmp(mBuffer, "ALTLOG", 6) == 0 &&
                     (mBuffer[6] == '\0' || mBuffer[6] == ' '))
            {
                cmd = CMD_ALTLOG;
                mLastCommand.cmd = CMD_ALTLOG;

                const char* arg = (mBuffer[6] == ' ') ? &mBuffer[7] : "";
                while (*arg == ' ')
                    ++arg;

                if (*arg == '\0')
                {
                    // Bare "ALTLOG": start continuous logging
                    mLastCommand.altLog.enable = 1;
                    mLastCommand.altLog.durationSec = 0;
                }
                else
                {
                    int val = atoi(arg);
                    if (val >= 2)
                    {
                        mLastCommand.altLog.enable = 1;
                        mLastCommand.altLog.durationSec = (uint16_t)(val > 3600 ? 3600 : val);
                    }
                    else
                    {
                        mLastCommand.altLog.enable = parseBoolean(arg) ? 1 : 0;
                        mLastCommand.altLog.durationSec = 0;
                    }
                }
            }
        }

        reset();
    }
    else
    {
        if (mPos < sizeof(mBuffer) - 1)
            mBuffer[mPos++] = (char)ch;
    }

    return cmd;
}

bool HostCommand::parseBoolean(const char* str)
{
    // True, False, On, Off, (number): >0 -> true, 0 -> false
    if (strcasecmp(str, "true") == 0)
        return true;
    if (strcasecmp(str, "false") == 0)
        return false;
    if (strcasecmp(str, "on") == 0)
        return true;
    if (strcasecmp(str, "off") == 0)
        return false;
    if (strcasecmp(str, "T") == 0)
        return true;
    if (strcasecmp(str, "F") == 0)
        return false;

    return atoi(str) == 0 ? false : true;
}
