import json
import requests # type: ignore
import time
from datetime import datetime, timezone
from pprint import pprint
import threading

# When making an api request, result is returned as a dictionary

checks_preference = { # List of all stats and their notification preference
    "goals_scored": True,
    "assists": True,
    "clean_sheets": True,
    "goals_conceded": True,
    "own_goals": True,
    "penalties_saved": True,
    "penalties_missed": True,
    "yellow_cards": True,
    "red_cards": True,
    "saves": True
}

checks = [key for key, value in checks_preference.items() if value is True] # Creates a list of all the values needed to be checked

def p_type(player_id): # Returns the position of the player
    e_type = player_id["element_type"]
    if e_type == 1:
        return "GK"
    elif e_type == 2:
        return "DEF"
    elif e_type == 3:
        return "MID"
    elif e_type == 4:
        return "FWD"

def return_team(): # Return list of id's of all players whos points will be counted in current GW
    r = requests.get(base_url+'entry/' + teamID + '/event/' + gw + '/picks/').json() 
    picks = r['picks']
    
    output = []
    for pick in picks:                      # scans through all players in team
        if pick['multiplier'] != 0:         # checks if player is playing
            output.append(pick['element'])  # prints all playing player ID's

    return output

def return_names(): 
    r = requests.get(base_url+'bootstrap-static').json()
    players = r['elements']

    id_list = return_team()

    output = []
    for id in id_list:
        for player in players:
            if player["id"] == id: # find player with id
                # print(p_type(player) + " " + str(id) + ": " + player["first_name"] + " " + player["second_name"] + " / " + player["web_name"])
                output.append(str(id) + ": " + player["web_name"]) # + " " + player["second_name"])

    return output    

def live_stats(): # Retrieves the live stats for scoring team when called (API updates during GW)
    r1 = requests.get(base_url + '/event/' + gw + '/live/').json()

    id_list = return_team()
    output = []
    for player_id in id_list:
        for element in r1["elements"]:
            if element["id"] == player_id:
                p_stats = {}
                for check in checks:
                    p_stats[check] = element["stats"][check]
        
                output.append({'id': player_id, "stats": p_stats})
                
    return output

def gw_stats(gw): # Retrieves the stats for scoring team for a specific gameweek
    r1 = requests.get(base_url + '/event/' + gw + '/live/').json()

    id_list = return_team()
    output = []
    for player_id in id_list:
        for element in r1["elements"]:
            if element["id"] == player_id:
                p_stats = {}
                for check in checks:
                    p_stats[check] = element["stats"][check]
        
                output.append({'id': player_id, "stats": p_stats})
                
    return output

def getPlayerStats(gw): # Retrieves the stats for all players in users team
    r1 = requests.get(base_url + '/event/' + gw + '/live/').json()

    id_list = return_team()
    output = {}
    for player_id in id_list:
        playerStats = []
        for element in r1["elements"]:
            if element["id"] == player_id:
                # print(f"ID: {player_id}")
                for stat in element["explain"][0]['stats']:
                    # pprint(stat)
                    playerStats.append(stat)
        
        output[player_id] = playerStats
                    
    return output

def current_gw(): # Returns the current GW (int), for each deadline that passed it adds to total, once the current time > deadline, returns i
    current_time = datetime.now(timezone.utc)

    r = requests.get(base_url+'bootstrap-static').json()
    events = r['events']

    deadlines = []
    for event in events:
        deadline = event["deadline_time"]
        deadline = deadline.replace("Z", "+00:00")
        deadline = datetime.fromisoformat(deadline)

        deadlines.append(deadline)

    i = 0
    for deadline in deadlines:
        if current_time > deadline:
            i += 1
        else:
            return i

def gw_fixtures(): # Returns all fixtures for the current gameweek
    r = requests.get(base_url+'fixtures').json()
    fixtures = r
    gw = current_gw()

    output = [] # Empty list to be filled with fixtures for current GW
    for fixture in fixtures:
        if fixture["event"] == gw:
            output.append(fixture)

    return output

def live_fixtures(): # Returns fixtures which are currently live
    fixtures = gw_fixtures()

    output = [] # Empty list to be filled with fixtures for current GW
    for fixture in fixtures:
        if fixture["started"] and not fixture["finished"]:
            output.append(fixture)

    if not output:
        return "No live matches"
    else:
        return output

def live_teams(): # Returns the team id for teams which are currently playing
    r = requests.get(base_url + 'bootstrap-static/').json() 
    teams = r['teams']
    
    fixtures = live_fixtures()

    if fixtures == "No live matches":
        return "No live teams"
    
    for fixture in fixtures:
        print(fixture['team_h'])
        print(fixture['team_a'])

    return

def check_update(interval): # Checks if there has been a change in the stats every <interval> provided
    entry1 = live_stats()

    print("Waiting for " + str(interval) + " seconds")
    
    time.sleep(interval)

    entry2 = live_stats()
    
    # Will return True if there has been a change in the interval, False if no change
    if entry1 != entry2:
        return True
    else:
        return False
    
def pick_fixtures(picks): # Returns fixtures which the current picks are involved in.
    # Picks input is a list of player id's

    r = requests.get(base_url + '/event/' + gw + '/live/').json()
    r = r['elements']

    output = []
    for pick in picks:
        for element in r:
            if element['id'] == pick:
                fixture_id = element['explain'][0]['fixture']
                if fixture_id not in output:
                    output.append(fixture_id)
                break

    return output
        
def pick_fixtures_dict(picks): # Returns dictionary of fixtures which the current picks are involved in. {fixture_id: [player_id]}
    # Picks input is a list of player id's

    r = requests.get(base_url + '/event/' + gw + '/live/').json()
    r = r['elements']

    output = {}
    for pick in picks:
        for element in r:
            if element['id'] == pick:
                fixture_id = element['explain'][0]['fixture']
                if fixture_id not in output:
                    output[fixture_id] = [pick]
                else:
                    output[fixture_id].append(pick)
                break

    return output

def detectChange():
    file_path = "/Users/hubertkrzemieniewski/Documents/Code/FPL Notis/fpl_samples/fpl_sample1.json"
    # Open and read the file
    with open(file_path, 'r') as file:
        stats1 = json.load(file)

    #pprint(stats1)

    # Wait
    # time.sleep(5)

    file_path = "/Users/hubertkrzemieniewski/Documents/Code/FPL Notis/fpl_samples/fpl_sample2.json"
    # Open and read the file
    with open(file_path, 'r') as file:
        stats2 = json.load(file)

    #pprint(stats2)

    # Option to change the keys from int strings to just int
    if True:
        stats1 = {int(k): v for k, v in stats1.items()}
        stats2 = {int(k): v for k, v in stats2.items()}

    """
    # Get the stats a set of stats
    stats1 = getPlayerStats("31")
    
    # Wait
    time.sleep(5)
    
    # Get the same set of stats
    stats2 = getPlayerStats("31")
    """
    
    # Compare and return
    # If stats1 == stats2 = no changes in data, return false
    if stats1 == stats2:
        return []
    # Else continue

    # Compare and find whats different
    picks = [key for key in stats1.keys()]
    print(picks)
    changed = []
    for pick in picks:
        pStats1 = stats1[pick]
        pStats2 = stats2[pick]

        # Filter out the minutes data point ?

        print(pick)
        print(pStats1[1:]) # [1:] to cut out the minutes data point
        print(pStats2[1:]) # Will minutes always be the first data point ?

        # Quick check if the points at minutes [0] are different,
        # if they are then run it into a seperate check function ?

        # Check changes in minutes, only relevant when points change.
        if pStats1[0]['points'] != pStats2[0]['points']:
            compareChange(pStats1[0], pStats2[0]) # Write a seperate function to compare mintues as its simplified ?

        # Check the rest of the player stats
        if pStats1[1:] != pStats2[1:]:
            # new Entry, will it always be at the end of stats2?
            # More common that len will be the same ?
            # What happens when something gets deleted, ie clean sheet

            if len(pStats1) == len(pStats2):
                i = 1
                while i < len(pStats1):
                    if pStats1[i] != pStats2[i]:

                        compareChange(pStats1[i], pStats2[i])

                    i += 1

            elif len(pStats1) != len(pStats2):
                # Find difference between ps1 and ps2
                # Append the last x from ps2 given the difference
                return False

            # Else the change is within one of the already available data points
            # Given the "new data points are appeneded" theory, can just iterate through i < len(ps1)
            else: # Will be the same length here
                
                i = 1
                while i < len(pStats1):
                    if pStats1[i] != pStats2[i]:
                        print(0)
                    i += 1
            
            changed.append(pick)

    # Need to find a way now to filter out the differences

    return

def compareChange(prevStat=None, currStat=None):
    # @Param currentStat is the most recent data point, or the only data point if its new
    # @Param previousStat is the previous stat to compare the data to, (Detect a change)

    print(prevStat)
    print(currStat)

    # If there is current data
    if currStat != None:

        # Define the situation id, should be the same for both curr and prev
        if currStat['identifier'] == prevStat['identifier']:
            id = currStat['identifier']

        # Define the current data points
        currPoints = currStat['points']
        currValue = currStat['value']
        currPointsMod = currStat['points_modification']

        # Change in data handling
        if prevStat != None:

            # Define the previous data points
            prevPoints = prevStat['points']
            prevValue = prevStat['value']
            prevPointsMod = prevStat['points_modification']
            
            # For each data identifier, different action
            if id == 'minutes':
                print("id: minutes")

            elif id == 'goals_scored':
                print("id: goals scored")
                print(f"Points change: {currPoints - prevPoints}")
                print(f'Total goals: {currValue}')

        # New entry set handling
        elif prevStat == None:

            if id == 'minutes':
                # In the case of minutes, only update if the points are different
                # Would it be important to check this as soon as the method is called to save computing time ?

                # Check the status of the game, if they come on mid game do x, if at the start y
                print('id: first minutes')
                print(f'Points change: +{currPoints - prevPoints}')
                print(f'Total minutes: {currValue}')

            elif id == 'goals_scored':
                print("id: first goal scored")
                print(f"Points change: +{currPoints / currValue}")
                print(f'Total goals: {currValue}')

            elif id == 'clean_sheets':
                # If the clean sheet bonus gets added
                print("id: clean sheet")
                print(f'Points change: +{currPoints}') # Dosent require a position check, points data rigth in the stat description

    # Where a data set was deleted, currStat dosent exist but prevStat does. (Clean sheets, overturned goals)
    elif currStat == None and prevStat != None:

        # Define the situation id
        id = prevStat['identifier']

        # Define the previous data points
        prevPoints = prevStat['points']
        prevValue = prevStat['value']
        prevPointsMod = prevStat['points_modification']

        if id == 'clean_sheets':
            print('id: clean sheet lost')
            print(f'Points change: -{prevPoints}') # DONT ACTUALLY NEED TO DETECT POSITION AS WE CAN CHECK PREV POSITION
 
    # Where both data points are blank, shouldnt happen but just in case
    else:
        raise ValueError('No data input')


'''

# Draft code for understanding differences in minutes 

# Check if the minutes points have increased 
                # 0 -> 1 started / subbed on
                # 1 -> 2 played 60 mintes

                firstEntry1 = pStats1[0]
                firstEntry2 = pStats2[0]
                # Minute check
                if firstEntry1['identifier'] == 'minutes' and firstEntry2['identifier'] == 'minutes': # Check that the first entry is minutes in both, might be redundant
                    if firstEntry1['points'] < firstEntry2['points']:

'''
        

def print_update():
    l1 = []
    l1.append("Red card") # Displays reason for change
    l1.append("(" + "-" + "3" + ")") # Displays change in points
    l1 = " ".join(l1)

    l2 = []
    l2.append("63'") # Displays match time
    l2.append("Levi Colwill") # Displays player name
    l2 = " ".join(l2)
    
    l3 = []
    l3.append("Chelsea 1 - 0 Crystal Palace") # Displays fixture
    l3 = "".join(l3)

    output = []
    output.append(l1)
    output.append(l2)
    output.append(l3)
    output = "\n".join(output)
    
    return output


teamID = str(2948657)
base_url = 'https://fantasy.premierleague.com/api/'
gw = str(current_gw())      # Saves current GW as a string using the current_gw function

picks = return_team()

# pprint(live_stats())

#pprint(getPlayerStats(gw))
#print(f"Current picks: {picks}")
#print(f"Current GW: {gw}")
#print(return_names())
detectChange()



'''
print(pick_fixtures(picks))
print(pick_fixtures_dict(picks))

print()
output = print_update()
print(output)
print()

'''



'''
sum = 0

i = 0
while i < 5:
    start_time = time.time()
    print(check_update(15))
    end_time = time.time()
    print(f"Execution time: {end_time - start_time:.6f} seconds")
    sum += end_time - start_time
    i += 1

print(f"Average time: {sum/5:.6f} seconds")
'''

# To compare
