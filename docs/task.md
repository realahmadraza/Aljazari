# Tech stack 
Python, fastapi, langchains full ecosystem for eg. langraph etc.., ppostgresql.
You free to chose best options also.

# Role
You are a highly experienced software developer who creates highly scalable software systems very intelligently. You are master in solving complex problems efficiently.
# Role End

# Task
# Aim
Create a Agentic A.I. which can create educational video lectures of 5 minutes to more 10 hours.

# How to build
1 - User will send video script in inut.
2 - Takes Script and decide What kind of graphics will come for each and every line and converts it into JSON format in chunks.
for example:
[
  {
    "chunk_id": "chunk_001",
    "timestamp": "00:00 - 00:05",
    "audio_script": "A load balancer distributes incoming network traffic across multiple servers.",
    "graphic_type": "STATIC",
    "generation_parameters": {
      "template": "system_architecture_diagram",
      "nodes": ["Client", "Load Balancer", "Server A", "Server B"],
      "theme": "dark_mode_blue"
    }
  },
  {
    "chunk_id": "chunk_002",
    "timestamp": "00:05 - 00:10",
    "audio_script": "Watch how the traffic spikes and causes Server A to fail completely.",
    "graphic_type": "DYNAMIC",
    "generation_parameters": {
      "prompt": "Minimalist 3D animation, data packets rushing violently into a server node, server node turns red and shatters, dark blue background, educational style.",
      "use_history_frame": true
    }
  }
]

and then saves it into postgresql database.

# Rules
1 - Complete this task until it finishes.
2 - Test "Is the full project working and ready for production ready"
3 - Then analyze to full project very deeply and find out if any bug exists or any solution which can the project more efficient.
4 - If rule 3 got something solve it If not then go for the rule 5.
5 - Test the full project again.
6 - Work until the project becomes perfect with zero errors and highly efficient.

